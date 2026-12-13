"""Search models on the AI models page, and the comparison on this catalogue.

An ONNX build of a picture-and-words model is added, checked and downloaded
like every other model (the `onnx-search` kind). Its two files end in
`.onnx`, a suffix every other model is refused for: these tests hold the
exception to exactly those two names. The comparison asks each model the
same searches (approved tags, the Looker's captions) of the same pictures
and stores nothing in the catalogue.

No real model is loaded here: ONNX Runtime and the tokenizer are stood in
for, and the pictures are flat colours.
"""

import asyncio
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import test_local_models_api as page_tests
from PIL import Image
from sqlalchemy import select
from test_local_models_api import URL, Site

from framefound.ai import embeddings, search_benchmark
from framefound.config import get_settings
from framefound.db.models import Asset, AssetTag, Frame, Library, LocalAiJob, Tag
from framefound.local_models import fake, files, kinds, runtimes
from framefound.local_models.hub import RepoFile, RepoInfo
from framefound.local_models.kinds import FasterWhisper, LlamaCpp, MlxVlm, MlxWhisper, OnnxSearch

site = page_tests.site

SIGLIP = "onnx-community/siglip2-demo-ONNX"
SIGLIP_BASE = "google/siglip2-demo"
BUILD = "5" * 40
VERSION = "1.19.2"
COMPARE = f"{URL}/search/compare"
REAL = {
    MlxVlm.name: MlxVlm(),
    LlamaCpp.name: LlamaCpp(),
    MlxWhisper.name: MlxWhisper(),
    FasterWhisper.name: FasterWhisper(),
    OnnxSearch.name: OnnxSearch(),
}
# As an ONNX model begins: field 1 (the format's version), then the version.
ONNX_HEAD = b"\x08\x08" + b"\x00" * 100


def listed(*, without: tuple[str, ...] = (), extra: tuple[RepoFile, ...] = ()) -> Any:
    found = (
        RepoFile("config.json", 2000, None, "c" * 40),
        RepoFile("tokenizer.json", 2_000_000, None, "e" * 40),
        RepoFile("preprocessor_config.json", 300, None, "b" * 40),
        RepoFile("onnx/vision_model.onnx", 370_000_000, "a" * 64, None),
        RepoFile("onnx/text_model.onnx", 1_100_000_000, "9" * 64, None),
        RepoFile("README.md", 900, None, "d" * 40),
        *extra,
    )
    return tuple(file for file in found if file.path not in without)


def page(
    found: Any = None,
    *,
    pipeline: str = "zero-shot-image-classification",
    tags: tuple[str, ...] = ("onnx", "siglip"),
    custom_code: bool = False,
) -> tuple[RepoInfo, files.FilePlan]:
    found = listed() if found is None else found
    info = RepoInfo(
        repo_id=SIGLIP,
        revision=BUILD,
        publisher="onnx-community",
        private=False,
        disabled=False,
        gated="",
        bases=(SIGLIP_BASE,),
        licence="apache-2.0",
        licence_name="",
        licence_url=None,
        library="transformers.js",
        pipeline=pipeline,
        tags=tags,
        custom_code=custom_code,
        modified_at=None,
        files=found,
    )
    return info, files.plan_files(found)


# --- what may come onto the disk ----------------------------------------------------


def test_only_the_two_halves_are_kept_of_everything_ending_in_onnx() -> None:
    others = (
        RepoFile("onnx/vision_model_quantized.onnx", 90_000_000, "8" * 64, None),
        RepoFile("onnx/model.onnx", 1_400_000_000, "7" * 64, None),
        RepoFile("vision_model.onnx", 370_000_000, "6" * 64, None),
    )
    plan = files.plan_files(listed(extra=others))
    assert sorted(file.path for file in plan.weights) == [
        "onnx/text_model.onnx",
        "onnx/vision_model.onnx",
    ]
    assert plan.suffixes == (".onnx",) and not plan.problems
    left = dict(plan.left_out)
    assert set(left) == {file.path for file in others}


def test_a_repository_of_other_onnx_files_alone_is_still_refused() -> None:
    plan = files.plan_files((RepoFile("model.onnx", 1_000_000, "9" * 64, None),))
    assert plan.weights == () and any("older file format" in problem for problem in plan.problems)


@pytest.mark.parametrize(
    "body", [b"\x80\x04\x95" + b"\x00" * 40, b"PK\x03\x04" + b"\x00" * 40, b"\x08", b""]
)
def test_a_file_that_does_not_begin_as_onnx_is_thrown_away(tmp_path: Path, body: bytes) -> None:
    path = tmp_path / "vision_model.onnx"
    path.write_bytes(body)
    wrong = files.check_file(path, RepoFile("onnx/vision_model.onnx", len(body), None, None))
    assert wrong == "onnx/vision_model.onnx is not an ONNX model, so it was thrown away."


def test_one_that_begins_as_onnx_is_kept(tmp_path: Path) -> None:
    path = tmp_path / "text_model.onnx"
    path.write_bytes(ONNX_HEAD)
    assert (
        files.check_file(path, RepoFile("onnx/text_model.onnx", len(ONNX_HEAD), None, None)) is None
    )


# --- the kind -------------------------------------------------------------------


def test_a_search_model_goes_to_onnx_runtime_with_only_the_files_it_reads() -> None:
    extra = (RepoFile("onnx/vision_model_fp16.onnx", 180_000_000, "1" * 64, None),)
    kind, support = kinds.choose(*page(listed(extra=extra)), REAL)
    assert kind is not None and kind.name == "onnx-search"
    assert kind.search and not kind.speech
    # Not "image": a search model is never offered the Looker's job.
    assert support.ok and support.takes == ("search",)
    (variant,) = support.variants
    assert variant.weights_bytes == 1_470_000_000
    assert sorted(file.path for file in variant.files) == [
        "README.md",
        "config.json",
        "onnx/text_model.onnx",
        "onnx/vision_model.onnx",
        "preprocessor_config.json",
        "tokenizer.json",
    ]


def test_what_onnx_runtime_refuses_it_refuses_in_words() -> None:
    kind = OnnxSearch()
    half = kind.supports(*page(listed(without=("onnx/text_model.onnx",))))
    assert not half.ok and "no ONNX build of both halves" in half.note
    bare = kind.supports(*page(listed(without=("tokenizer.json",))))
    assert not bare.ok and "missing a file" in bare.note
    other = kind.supports(*page(pipeline="image-classification", tags=("onnx",)))
    assert not other.ok and "does not say it is one" in other.note
    code = kind.supports(*page(custom_code=True))
    assert not code.ok and code.note == files.NEEDS_CODE
    with pytest.raises(RuntimeError, match="not started by the model server"):
        kind.serve(Path("a"), Path("b"), "", 1, "k", Path("c"))


def test_no_speech_program_takes_a_search_model_and_search_takes_no_speech_model() -> None:
    for name in (MlxWhisper.name, FasterWhisper.name):
        assert not REAL[name].supports(*page()).ok
    from test_processor_speech_model import page as ct2_page

    assert not OnnxSearch().supports(*ct2_page()).ok


# --- the model itself, with ONNX Runtime stood in for -------------------------------


class Out:
    def __init__(self, name: str) -> None:
        self.name = name


class Session:
    """What an ONNX session is asked, and a vector back under a given name."""

    def __init__(self, inputs: tuple[str, ...], outputs: tuple[str, ...], width: int = 4) -> None:
        self._inputs, self._outputs, self._width = inputs, outputs, width
        self.fed: list[dict[str, Any]] = []

    def get_inputs(self) -> list[Out]:
        return [Out(name) for name in self._inputs]

    def get_outputs(self) -> list[Out]:
        return [Out(name) for name in self._outputs]

    def run(self, _wanted: Any, fed: dict[str, Any]) -> list[Any]:
        self.fed.append(fed)
        answers = []
        for name in self._outputs:
            if name == "last_hidden_state":
                answers.append(np.ones((1, 7, self._width), dtype="float32"))
            else:
                answers.append(
                    np.asarray([[3.0, 4.0] + [0.0] * (self._width - 2)], dtype="float32")
                )
        return answers


class Encoded:
    def __init__(self, ids: list[int]) -> None:
        self.ids = ids
        self.attention_mask = [1] * len(ids)


class Tokens:
    def encode(self, text: str) -> Encoded:
        return Encoded([len(word) for word in text.split()])


def model_folder(tmp_path: Path, prep: dict[str, Any]) -> Path:
    import json

    (tmp_path / "preprocessor_config.json").write_text(json.dumps(prep), encoding="utf-8")
    return tmp_path


def test_a_picture_is_prepared_as_the_models_own_settings_say(tmp_path: Path) -> None:
    folder = model_folder(
        tmp_path,
        {
            "size": {"height": 16, "width": 24},
            "image_mean": [0.5, 0.5, 0.5],
            "image_std": [0.5, 0.5, 0.5],
            "resample": 2,
            "do_center_crop": False,
        },
    )
    picture = tmp_path / "white.png"
    Image.new("RGB", (300, 100), (255, 255, 255)).save(picture)
    provider = embeddings.OnnxSearchProvider(folder, "siglip-demo")
    provider._vision = Session(("pixel_values",), ("last_hidden_state", "pooler_output"))
    found = provider.embed_image(picture)
    (fed,) = provider._vision.fed
    # Stretched to the size named (SigLIP does not crop), and white is +1.
    assert fed["pixel_values"].shape == (1, 3, 16, 24)
    assert np.allclose(fed["pixel_values"], 1.0)
    # The pooled vector, by name, made one long; not the first output.
    assert found.model_name == "siglip-demo" and np.allclose(found.vector, [0.6, 0.8, 0, 0])


def test_with_no_settings_a_picture_is_prepared_as_clip_always_was(tmp_path: Path) -> None:
    folder = model_folder(
        tmp_path, {"size": {"shortest_edge": 32}, "do_center_crop": True, "crop_size": 32}
    )
    picture = tmp_path / "wide.png"
    Image.new("RGB", (200, 100), (0, 0, 0)).save(picture)
    provider = embeddings.OnnxSearchProvider(folder, "clip-demo")
    provider._vision = Session(("pixel_values",), ("image_embeds",))
    provider.embed_image(picture)
    assert provider._vision.fed[0]["pixel_values"].shape == (1, 3, 32, 32)


def test_words_are_fed_under_the_names_the_model_asks_for(tmp_path: Path) -> None:
    provider = embeddings.OnnxSearchProvider(model_folder(tmp_path, {}), "clip-demo")
    provider._tokenizer = Tokens()
    provider._text = Session(("input_ids", "attention_mask"), ("text_embeds",))
    found = provider.embed_text("red barn")
    (fed,) = provider._text.fed
    assert fed["input_ids"].tolist() == [[3, 4]] and fed["attention_mask"].tolist() == [[1, 1]]
    assert np.allclose(found.vector, [0.6, 0.8, 0, 0])
    with pytest.raises(embeddings.EmbeddingUnavailable, match="Empty"):
        provider.embed_text("   ")


def test_a_model_that_gives_no_single_vector_is_refused_in_words(tmp_path: Path) -> None:
    provider = embeddings.OnnxSearchProvider(model_folder(tmp_path, {}), "odd")
    provider._tokenizer = Tokens()
    provider._text = Session(("input_ids",), ("last_hidden_state",))
    with pytest.raises(embeddings.EmbeddingUnavailable, match="no single vector"):
        provider.embed_text("red barn")


# --- the score ------------------------------------------------------------------


def test_the_score_is_the_share_of_right_answers_that_could_be_in_the_first_n() -> None:
    a, b, c, d = (uuid.uuid4() for _ in range(4))
    assert search_benchmark.recall([a, b, c], frozenset({a, c}), 10) == 1.0
    assert search_benchmark.recall([a, b, c], frozenset({d}), 10) == 0.0
    # Thirty right answers cannot all be in the first ten: ten of them can.
    many = frozenset(uuid.uuid4() for _ in range(30))
    ranked = [*list(many)[:5], *(uuid.uuid4() for _ in range(5))]
    assert search_benchmark.recall(ranked, many, 10) == 0.5
    assert search_benchmark.recall([], frozenset(), 10) == 0.0


# --- on a catalogue -------------------------------------------------------------

COLOURS = {"barn": (200, 30, 30), "field": (30, 200, 30), "pond": (30, 30, 200)}


class ByColour:
    """A stand-in model: a picture is its colour, a word is the colour it
    names. `blind` is one that sees every picture alike."""

    def __init__(self, name: str, *, blind: bool = False) -> None:
        self.model_name, self.blind = name, blind

    def load(self) -> None:
        pass

    def release(self) -> None:
        pass

    def embed_image(self, path: Path) -> embeddings.EmbeddingResult:
        if self.blind:
            return embeddings.EmbeddingResult([1.0, 0.0, 0.0], self.model_name)
        with Image.open(path) as picture:
            colour = np.asarray(picture.convert("RGB").resize((1, 1)), dtype="float32")[0, 0]
        return embeddings.EmbeddingResult(
            (colour / np.linalg.norm(colour)).tolist(), self.model_name
        )

    def embed_text(self, text: str) -> embeddings.EmbeddingResult:
        colour = np.asarray(
            next((rgb for word, rgb in COLOURS.items() if word in text), (90, 90, 90)),
            dtype="float32",
        )
        return embeddings.EmbeddingResult(
            (colour / np.linalg.norm(colour)).tolist(), self.model_name
        )


async def a_catalogue(place: Site) -> dict[str, list[uuid.UUID]]:
    """Four pictures of each colour. Barns were tagged by hand, fields began
    as suggestions, ponds are tagged on two files only; one pond has a
    caption."""
    data = get_settings().data_dir
    (data / "frames").mkdir(parents=True, exist_ok=True)
    made: dict[str, list[uuid.UUID]] = {}
    async with place.factory() as db:
        library = Library(name="Intel", root_path=str(place.tmp))
        db.add(library)
        tags = {name: Tag(name=name, slug=name) for name in COLOURS}
        db.add_all(tags.values())
        await db.flush()
        for name, colour in COLOURS.items():
            for index in range(4):
                asset = Asset(
                    library_id=library.id,
                    relative_path=f"{name}-{index}.jpg",
                    filename=f"{name}-{index}.jpg",
                    extension="jpg",
                    media_type="image",
                    size_bytes=1,
                    mtime=datetime(2026, 12, 10),  # noqa: DTZ001 - as the scanner stores it
                    processing_status="ready",
                    availability="online",
                    look_caption="A pond behind the barn" if (name, index) == ("pond", 0) else None,
                )
                db.add(asset)
                await db.flush()
                relative = f"frames/{asset.id}.png"
                Image.new("RGB", (8, 8), colour).save(data / relative)
                db.add(
                    Frame(
                        asset_id=asset.id,
                        ts_ms=0,
                        relative_path=relative,
                        embedding=[0.0] * 512,
                        created_at=datetime(2026, 12, 10, tzinfo=UTC),
                    )
                )
                made.setdefault(name, []).append(asset.id)
                if name == "barn":
                    db.add(AssetTag(asset_id=asset.id, tag_id=tags[name].id, source="manual"))
                elif name == "field":
                    db.add(
                        AssetTag(
                            asset_id=asset.id,
                            tag_id=tags[name].id,
                            source="confirmed" if index else "manual",
                            origin="clip",
                        )
                    )
                elif index < 2:
                    db.add(AssetTag(asset_id=asset.id, tag_id=tags[name].id, source="manual"))
                else:
                    db.add(AssetTag(asset_id=asset.id, tag_id=tags[name].id, source="suggested"))
        await db.commit()
    return made


async def test_the_questions_are_approved_tags_and_captions_typed_tags_apart(site: Site) -> None:
    made = await a_catalogue(site)
    async with site.factory() as db:
        found = await search_benchmark.material(db, get_settings())
    assert len(found.pictures) == 12 and found.indexed_frames == 12
    asked = {one.text: one for one in found.questions}
    # A tag on two files says too little; a suggestion nobody judged is not an answer.
    assert set(asked) == {"barn", "field", "A pond behind the barn"}
    assert asked["barn"].typed and asked["barn"].right == frozenset(made["barn"])
    # One file of "field" was a suggestion somebody confirmed, and the rest
    # were proposed by the present model: not a typed tag.
    assert not asked["field"].typed and len(asked["field"].right) == 4
    assert asked["A pond behind the barn"].kind == "caption"
    assert asked["A pond behind the barn"].right == frozenset({made["pond"][0]})
    # The same pictures in the same order on every run.
    async with site.factory() as db:
        again = await search_benchmark.material(db, get_settings())
    assert again == found


async def test_with_nothing_to_compare_on_it_says_what_is_missing(site: Site) -> None:
    preview = (await site.client.get(COMPARE)).json()
    assert preview["problem"] == search_benchmark.NO_PICTURES and preview["job"] is None
    assert [one["name"] for one in preview["models"]] == ["clip-onnx/clip-vit-base-patch32"]
    refused = await site.client.post(COMPARE)
    assert refused.status_code == 409 and search_benchmark.NO_PICTURES in refused.text


def siglip_page() -> dict[str, Any]:
    return {
        "private": False,
        "disabled": False,
        "gated": False,
        "id": SIGLIP,
        "author": "onnx-community",
        "sha": BUILD,
        "lastModified": "2026-10-01T00:00:00.000Z",
        "library_name": "transformers.js",
        "pipeline_tag": "zero-shot-image-classification",
        "tags": ["onnx", "siglip", "license:apache-2.0", f"base_model:{SIGLIP_BASE}"],
        "cardData": {"base_model": SIGLIP_BASE, "license": "apache-2.0"},
        "config": {},
        "siblings": [
            {"rfilename": "README.md", "size": 600},
            {"rfilename": "config.json", "size": 300},
            {"rfilename": "tokenizer.json", "size": 900},
            {"rfilename": "preprocessor_config.json", "size": 300},
            {
                "rfilename": "onnx/vision_model.onnx",
                "size": 370_000_000,
                "lfs": {"sha256": "5a" * 32, "size": 370_000_000},
            },
            {
                "rfilename": "onnx/text_model.onnx",
                "size": 1_100_000_000,
                "lfs": {"sha256": "5b" * 32, "size": 1_100_000_000},
            },
        ],
    }


def base_page() -> dict[str, Any]:
    return {
        **siglip_page(),
        "id": SIGLIP_BASE,
        "author": "google",
        "library_name": "transformers",
        "tags": ["siglip", "license:apache-2.0"],
        "cardData": {"license": "apache-2.0"},
        "siblings": [
            {"rfilename": "README.md", "size": 600},
            {"rfilename": "config.json", "size": 300},
            {
                "rfilename": "model.safetensors",
                "size": 1_500_000_000,
                "lfs": {"sha256": "5c" * 32, "size": 1_500_000_000},
            },
        ],
    }


async def with_siglip(place: Site, *, body: bytes = ONNX_HEAD) -> str:
    """ONNX Runtime among the install's programs, and a search model
    downloaded through the page; the model's id."""
    python = place.tmp / "own" / "python"
    python.parent.mkdir(exist_ok=True)
    python.touch()

    class Own(OnnxSearch):
        interpreter = str(python)

        def own_version(self) -> str | None:
            return VERSION

    place.kinds["onnx-search"] = Own()
    for payload in (siglip_page(), base_page()):
        place.hub.payloads[payload["id"]] = payload
    for half in files.ONNX_WEIGHTS:
        place.hub.contents[(SIGLIP, half)] = body
    place.hub.shrink(SIGLIP)
    saved = await place.client.put(
        f"{URL}/publishers",
        json={
            "makers": ["google", "allenai", "nvidia", "apple"],
            "converters": ["mlx-community", "onnx-community"],
        },
    )
    assert saved.status_code == 200, saved.text
    runner = fake.FakeRunner({"python": (0, f"{VERSION}\n")})
    runtimes.install(Own(), VERSION, place.runtimes, run=runner)
    runtimes.activate(place.runtimes, "onnx-search", VERSION)
    return await place.installed(SIGLIP, BUILD)


def stand_ins(monkeypatch: pytest.MonkeyPatch, *, blind: tuple[str, ...] = ()) -> None:
    def provider(self: search_benchmark.Entrant, _settings: Any) -> ByColour:
        return ByColour(self.name, blind=self.model_id is None or self.name in blind)

    monkeypatch.setattr(search_benchmark.Entrant, "provider", provider)


async def test_a_search_model_is_added_through_the_same_check_and_compared(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await a_catalogue(site)
    model_id = await with_siglip(site)
    stand_ins(monkeypatch)
    overview = await site.overview()
    (row,) = [one for one in overview["models"] if one["id"] == model_id]
    assert row["runtime"] == "onnx-search" and row["takes"] == ["search"]
    assert any(one["name"] == "onnx-search" and one["search"] for one in overview["runtimes"])

    preview = (await site.client.get(COMPARE)).json()
    assert (preview["pictures"], preview["typed_tags"], preview["other_tags"]) == (12, 1, 1)
    assert preview["captions"] == 1 and preview["problem"] is None
    names = [one["name"] for one in preview["models"]]
    assert names == ["clip-onnx/clip-vit-base-patch32", f"{SIGLIP}@{BUILD[:7]}"]
    assert all(one["left_out"] is None for one in preview["models"])

    assert (await site.client.post(COMPARE)).status_code == 202
    again = await site.client.post(COMPARE)
    assert again.status_code == 409 and "already waiting or running" in again.text
    await site.drain()
    shown = (await site.client.get(COMPARE)).json()
    assert shown["job"]["state"] == "done"
    result = shown["result"]
    assert (result["pictures"], result["indexed_frames"]) == (12, 12)
    old, new = result["models"]
    # The stand-in for today's model sees every picture alike; the new one
    # tells them apart, so every right answer is in its first ten.
    assert old["built_in"] and not new["built_in"]
    assert new["found"]["typed_tags"] == {"questions": 1, "in_first_10": 1.0, "in_first_20": 1.0}
    assert new["found"]["other_tags"]["in_first_10"] == 1.0
    assert new["found"]["captions"]["questions"] == 1
    assert (new["dimensions"], new["pictures"]) == (3, 12)
    assert new["index_bytes"] == 12 * 3 * 4
    assert new["per_thousand_seconds"] > 0 and new["search_seconds"] >= 0
    # Nothing was written to the catalogue: every frame's vector is as it was.
    async with site.factory() as db:
        vectors = (await db.scalars(select(Frame.embedding))).all()
        assert all(vector == [0.0] * 512 for vector in vectors)
        job = (
            await db.execute(select(LocalAiJob).where(LocalAiJob.kind == "search_compare"))
        ).scalar_one()
        assert job.priority == 3


async def test_a_model_that_fails_is_left_out_with_what_it_said_and_the_rest_go_on(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await a_catalogue(site)
    await with_siglip(site)

    def provider(self: search_benchmark.Entrant, _settings: Any) -> Any:
        if self.model_id is None:
            return ByColour(self.name)

        class Broken(ByColour):
            def load(self) -> None:
                raise embeddings.EmbeddingUnavailable("ONNX Runtime could not load it: bad graph")

        return Broken(self.name)

    monkeypatch.setattr(search_benchmark.Entrant, "provider", provider)
    assert (await site.client.post(COMPARE)).status_code == 202
    await site.drain()
    old, new = (await site.client.get(COMPARE)).json()["result"]["models"]
    assert old["left_out"] is None and old["found"]["typed_tags"]["in_first_10"] == 1.0
    assert new["left_out"] == "ONNX Runtime could not load it: bad graph"


def by_hand(tmp_path: Path, count: int) -> search_benchmark.Material:
    """`count` red pictures and one question, with no catalogue behind them."""
    pictures = []
    for index in range(count):
        path = tmp_path / f"{index}.jpg"
        Image.new("RGB", (8, 8), COLOURS["barn"]).save(path)
        pictures.append(search_benchmark.Picture(uuid.uuid4(), path.name, path))
    question = search_benchmark.Question(
        "barn", "tag", True, frozenset(one.asset_id for one in pictures)
    )
    return search_benchmark.Material(tuple(pictures), (question,), count)


async def test_a_cancelled_comparison_stops_the_model_it_was_measuring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Saying how far it is is where a cancel is heard, in the loop; the
    pictures are prepared in a thread. The thread has to be told, or the
    job reads as cancelled while the model works on to the last picture."""
    found = by_hand(tmp_path, 200)
    seen: list[str] = []

    class Counting(ByColour):
        def embed_image(self, path: Path) -> embeddings.EmbeddingResult:
            seen.append(path.name)
            time.sleep(0.005)
            return super().embed_image(path)

    monkeypatch.setattr(
        search_benchmark.Entrant, "provider", lambda self, _settings: Counting(self.name)
    )

    class Cancelled(Exception):
        pass

    async def said(done: int, _total: int, _message: str) -> None:
        if done >= 25:
            raise Cancelled

    entrant = search_benchmark.Entrant("one", folder=tmp_path)
    with pytest.raises(Cancelled):
        await search_benchmark.run(found, [entrant], get_settings(), said=said)
    stopped_at = len(seen)
    assert 25 <= stopped_at < 200
    await asyncio.sleep(0.1)
    assert len(seen) == stopped_at, "the thread went on after the comparison ended"


async def test_a_comparison_stopped_from_outside_waits_for_its_thread_to_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = by_hand(tmp_path, 200)
    seen: list[str] = []

    class Counting(ByColour):
        def embed_image(self, path: Path) -> embeddings.EmbeddingResult:
            seen.append(path.name)
            time.sleep(0.005)
            return super().embed_image(path)

    monkeypatch.setattr(
        search_benchmark.Entrant, "provider", lambda self, _settings: Counting(self.name)
    )
    entrant = search_benchmark.Entrant("one", folder=tmp_path)
    task = asyncio.ensure_future(search_benchmark.run(found, [entrant], get_settings()))
    while len(seen) < 5:
        await asyncio.sleep(0.005)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    stopped_at = len(seen)
    assert stopped_at < 200
    await asyncio.sleep(0.1)
    assert len(seen) == stopped_at, "the thread went on after the comparison ended"


def test_the_model_in_use_is_loaded_before_its_pictures_are_timed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Today's model loaded itself at the first picture, so its load (and a
    first download) counted as slowness; the others were loaded first."""
    order: list[str] = []
    provider = embeddings.ClipOnnxProvider()
    monkeypatch.setattr(provider, "_vision_session", lambda: order.append("vision"))
    monkeypatch.setattr(provider, "_text_session", lambda: order.append("text"))
    monkeypatch.setattr(provider, "_tok", lambda: order.append("tokenizer"))
    provider.load()
    assert order == ["vision", "text", "tokenizer"]

    class Slow(ByColour):
        def load(self) -> None:
            time.sleep(0.3)

    monkeypatch.setattr(search_benchmark.Entrant, "provider", lambda self, _s: Slow(self.name))
    found = by_hand(tmp_path, 3)
    row = search_benchmark._measure(
        search_benchmark.Entrant("clip"), found, get_settings(), lambda _index: None
    )
    assert row["built_in"] and row["load_seconds"] >= 0.3
    assert row["picture_seconds"] < 0.3


def test_a_model_that_refuses_what_it_is_fed_fails_in_words(tmp_path: Path) -> None:
    """A graph that loads can still refuse its input; ONNX Runtime raises
    its own error for that, which nothing was waiting for."""

    class Refusing(Session):
        def run(self, _wanted: Any, fed: dict[str, Any]) -> list[Any]:
            raise RuntimeError("[ONNXRuntimeError] : 2 : INVALID_ARGUMENT : Got: 224 Expected: 256")

    picture = tmp_path / "one.jpg"
    Image.new("RGB", (8, 8), COLOURS["barn"]).save(picture)
    provider = embeddings.OnnxSearchProvider(model_folder(tmp_path, {}), "one")
    provider._vision = Refusing(("pixel_values",), ("image_embeds",))
    provider._text = Refusing(("input_ids",), ("text_embeds",))
    provider._tokenizer = Tokens()
    with pytest.raises(embeddings.EmbeddingUnavailable, match="would not take the picture.*224"):
        provider.embed_image(picture)
    with pytest.raises(embeddings.EmbeddingUnavailable, match="would not take the words"):
        provider.embed_text("a red barn")


async def test_a_model_that_refuses_every_picture_is_left_out_and_the_rest_go_on(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await a_catalogue(site)
    await with_siglip(site)

    def provider(self: search_benchmark.Entrant, _settings: Any) -> Any:
        if self.model_id is None:
            return ByColour(self.name)

        class Refusing(ByColour):
            def embed_image(self, path: Path) -> embeddings.EmbeddingResult:
                raise embeddings.EmbeddingUnavailable(
                    "The model would not take the picture as FrameFound prepared it: bad size"
                )

        return Refusing(self.name)

    monkeypatch.setattr(search_benchmark.Entrant, "provider", provider)
    assert (await site.client.post(COMPARE)).status_code == 202
    await site.drain()
    old, new = (await site.client.get(COMPARE)).json()["result"]["models"]
    assert old["left_out"] is None
    assert "would not take the picture" in new["left_out"]


async def test_a_model_too_big_for_the_budget_in_force_is_listed_with_the_reason(
    site: Site,
) -> None:
    await a_catalogue(site)
    model_id = await with_siglip(site)
    await site.needs(model_id, 30.0)
    _old, new = (await site.client.get(COMPARE)).json()["models"]
    assert new["left_out"] and "budget" in new["left_out"]


async def test_a_search_models_test_prepares_one_picture_and_one_sentence(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await a_catalogue(site)
    model_id = await with_siglip(site)
    stand_ins(monkeypatch)
    started = await site.client.post(f"{URL}/models/{model_id}/test")
    assert started.status_code == 202, started.text
    await site.drain()
    async with site.factory() as db:
        job = (await db.execute(select(LocalAiJob).where(LocalAiJob.kind == "test"))).scalar_one()
    assert job.state == "done", job.message
    assert job.result["kind"] == "search" and "3 numbers each" in job.result["raw"]
    assert job.result["sample"]["filename"].endswith(".jpg")
    assert job.result["model"]["repo_id"] == SIGLIP
    # The page is told it was a search model's Test, so it shows the sentence
    # and not an empty card (the API once dropped a kind it did not know).
    shown = next(one for one in (await site.overview())["models"] if one["id"] == model_id)
    assert shown["test"]["kind"] == "search" and "3 numbers each" in shown["test"]["raw"]


async def test_a_download_that_is_not_onnx_never_becomes_a_model(site: Site) -> None:
    model_id = await with_siglip(site, body=b"\x80\x04\x95" + b"\x00" * 100)
    row = next(model for model in (await site.overview())["models"] if model["id"] == model_id)
    assert row["state"] != "installed"
    names = [one["name"] for one in (await site.client.get(COMPARE)).json()["models"]]
    assert names == ["clip-onnx/clip-vit-base-patch32"]
