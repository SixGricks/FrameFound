"""Visual embeddings: CLIP image and text encoders in one shared space.

Runtime choice (ADR-0017): ONNX Runtime rather than PyTorch. Official torch
wheels require AVX and will not load on older Xeons; ONNX Runtime dispatches
kernels at runtime from CPUID and runs on SSE4.2. Measured on a 2010-era
Westmere: 288 ms per image, 35 ms per query — indexing is a one-time
background cost, and search stays interactive regardless.

Both encoders output 512-dim vectors into the same space, which is what makes
"red barn at sunset" match a photograph nobody ever captioned.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import structlog

from framefound.ai.runtime import models_dir, onnx_providers
from framefound.config import get_settings

log = structlog.get_logger()

MODEL_REPO = "Xenova/clip-vit-base-patch32"
DIMENSIONS = 512
IMAGE_SIZE = 224
# CLIP's published preprocessing constants; changing them silently degrades
# match quality, so they live here rather than being re-derived.
PIXEL_MEAN = (0.48145466, 0.4578275, 0.40821073)
PIXEL_STD = (0.26862954, 0.26130258, 0.27577711)
MAX_TEXT_TOKENS = 77


class EmbeddingUnavailable(RuntimeError):
    """The embedding runtime or model cannot be loaded on this host."""


class PictureUnreadable(EmbeddingUnavailable):
    """This one picture could not be read; the model is not at fault."""


@dataclass(frozen=True)
class EmbeddingResult:
    vector: list[float]
    model_name: str


class EmbeddingProvider(Protocol):
    def embed_image(self, path: Path) -> EmbeddingResult: ...
    def embed_text(self, text: str) -> EmbeddingResult: ...


def _l2_normalise(values: Any) -> list[float]:
    import numpy as np

    array = np.asarray(values, dtype="float32").reshape(-1)
    norm = float(np.linalg.norm(array))
    if norm == 0.0:
        return [0.0] * len(array)
    normalised: list[float] = (array / norm).astype("float32").tolist()
    return normalised


class ClipOnnxProvider:
    """CLIP ViT-B/32 via ONNX Runtime. Sessions load lazily and are reused."""

    def __init__(
        self, threads: int = 3, cache_dir: str | None = None, providers: list[str] | None = None
    ) -> None:
        self._threads = threads
        self._cache_dir = cache_dir or models_dir()
        # None: whatever FRAMEFOUND_ONNX_PROVIDER selects (ai/runtime.py).
        self._providers = providers
        self._vision: Any = None
        self._text: Any = None
        self._tokenizer: Any = None

    @property
    def model_name(self) -> str:
        return f"clip-onnx/{MODEL_REPO.split('/')[-1]}"

    def _session(self, filename: str) -> Any:
        try:
            import onnxruntime as ort
            from huggingface_hub import hf_hub_download
        except ImportError as err:
            raise EmbeddingUnavailable(
                "Visual search support is not installed on this server"
            ) from err
        options = ort.SessionOptions()
        options.intra_op_num_threads = self._threads
        path = hf_hub_download(MODEL_REPO, filename, cache_dir=self._cache_dir)
        return ort.InferenceSession(path, options, providers=self._providers or onnx_providers())

    def _vision_session(self) -> Any:
        if self._vision is None:
            log.info("embeddings.loading_vision_model", model=MODEL_REPO)
            self._vision = self._session("onnx/vision_model.onnx")
        return self._vision

    def _text_session(self) -> Any:
        if self._text is None:
            log.info("embeddings.loading_text_model", model=MODEL_REPO)
            self._text = self._session("onnx/text_model.onnx")
        return self._text

    def load(self) -> None:
        """Both halves and the tokenizer now, not at the first picture and
        the first search: a comparison times loading apart from the work."""
        self._vision_session()
        self._text_session()
        self._tok()

    def _tok(self) -> Any:
        if self._tokenizer is None:
            # Same conversion _session performs. Without it, embed_text on a
            # server missing the ai extra raised a raw ModuleNotFoundError
            # that no caller's EmbeddingUnavailable handling could catch —
            # found when creating a listing 500'd instead of degrading to
            # unlabelled items.
            try:
                from huggingface_hub import hf_hub_download
                from tokenizers import Tokenizer
            except ImportError as err:
                raise EmbeddingUnavailable(
                    "Visual search support is not installed on this server"
                ) from err

            self._tokenizer = Tokenizer.from_file(
                hf_hub_download(MODEL_REPO, "tokenizer.json", cache_dir=self._cache_dir)
            )
        return self._tokenizer

    def _preprocess(self, path: Path) -> Any:
        import numpy as np
        from PIL import Image

        with Image.open(path) as img:
            image = img.convert("RGB")
            # Resize shortest side, then centre crop — CLIP's own recipe.
            width, height = image.size
            scale = IMAGE_SIZE / min(width, height)
            image = image.resize(
                (max(IMAGE_SIZE, round(width * scale)), max(IMAGE_SIZE, round(height * scale))),
                Image.Resampling.BICUBIC,
            )
            left = (image.width - IMAGE_SIZE) // 2
            top = (image.height - IMAGE_SIZE) // 2
            image = image.crop((left, top, left + IMAGE_SIZE, top + IMAGE_SIZE))
            pixels = np.asarray(image, dtype="float32") / 255.0

        pixels = (pixels - np.asarray(PIXEL_MEAN, dtype="float32")) / np.asarray(
            PIXEL_STD, dtype="float32"
        )
        return pixels.transpose(2, 0, 1)[None, ...].astype("float32")

    def embed_image(self, path: Path) -> EmbeddingResult:
        try:
            pixels = self._preprocess(path)
        except Exception as err:
            raise EmbeddingUnavailable("The image could not be read") from err
        outputs = self._vision_session().run(None, {"pixel_values": pixels})
        return EmbeddingResult(_l2_normalise(outputs[0]), self.model_name)

    def embed_text(self, text: str) -> EmbeddingResult:
        import numpy as np

        ids = self._tok().encode(text).ids[:MAX_TEXT_TOKENS]
        if not ids:
            raise EmbeddingUnavailable("Empty query")
        outputs = self._text_session().run(None, {"input_ids": np.asarray([ids], dtype="int64")})
        return EmbeddingResult(_l2_normalise(outputs[0]), self.model_name)


SEARCH_VISION = "onnx/vision_model.onnx"
SEARCH_TEXT = "onnx/text_model.onnx"
# The outputs that are the vector search compares, by the names the
# exporters give them, in the order they are looked for.
_VECTOR_OUTPUTS = ("image_embeds", "text_embeds", "pooler_output")
_RESAMPLE = {0: "NEAREST", 1: "LANCZOS", 2: "BILINEAR", 3: "BICUBIC"}


def _side(value: Any, default: int) -> tuple[int, int] | int:
    """A preprocessor's `size`: (height, width) for a fixed size, one number
    for "shortest side"."""
    if isinstance(value, int):
        return value
    if isinstance(value, dict):
        if "height" in value and "width" in value:
            return int(value["height"]), int(value["width"])
        if "shortest_edge" in value:
            return int(value["shortest_edge"])
    return default


class OnnxSearchProvider:
    """A search model from the model library: the ONNX build of a model that
    puts pictures and words in one space (CLIP, SigLIP 2 and the like).

    Nothing about the model is assumed. How a picture is prepared is read
    from its `preprocessor_config.json` (size, crop, mean and spread), how
    words are padded from its tokenizer files, and what each half is fed
    from the ONNX files themselves. The files are those the AI models page
    downloaded and checked; nothing is fetched here.
    """

    def __init__(
        self, folder: Path, name: str, threads: int = 3, providers: list[str] | None = None
    ) -> None:
        self._folder = folder
        self._name = name
        self._threads = threads
        self._providers = providers
        self._vision: Any = None
        self._text: Any = None
        self._tokenizer: Any = None
        self._prep: dict[str, Any] | None = None

    @property
    def model_name(self) -> str:
        return self._name

    @property
    def folder(self) -> Path:
        return self._folder

    def _read(self, filename: str) -> dict[str, Any]:
        import json

        try:
            found = json.loads((self._folder / filename).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return found if isinstance(found, dict) else {}

    def _session(self, filename: str) -> Any:
        try:
            import onnxruntime as ort
        except ImportError as err:
            raise EmbeddingUnavailable(
                "Visual search support is not installed on this server"
            ) from err
        options = ort.SessionOptions()
        options.intra_op_num_threads = self._threads
        try:
            return ort.InferenceSession(
                str(self._folder / filename), options, providers=self._providers or onnx_providers()
            )
        except Exception as err:
            raise EmbeddingUnavailable(
                f"ONNX Runtime could not load {filename}: {str(err).splitlines()[0][:200]}"
            ) from err

    def load(self) -> None:
        """Load both halves now (so a caller can time the load apart)."""
        if self._vision is None:
            self._vision = self._session(SEARCH_VISION)
        if self._text is None:
            self._text = self._session(SEARCH_TEXT)
        self._tok()

    def release(self) -> None:
        self._vision = self._text = self._tokenizer = None

    def _settings(self) -> dict[str, Any]:
        if self._prep is None:
            self._prep = self._read("preprocessor_config.json")
        return self._prep

    def _preprocess(self, path: Path) -> Any:
        import numpy as np
        from PIL import Image

        prep = self._settings()
        size = _side(prep.get("size"), IMAGE_SIZE)
        crop = _side(prep.get("crop_size"), 0) if prep.get("do_center_crop") else 0
        resample = getattr(
            Image.Resampling, _RESAMPLE.get(int(prep.get("resample") or 3), "BICUBIC")
        )
        mean = np.asarray(prep.get("image_mean") or PIXEL_MEAN, dtype="float32")
        spread = np.asarray(prep.get("image_std") or PIXEL_STD, dtype="float32")
        with Image.open(path) as img:
            image = img.convert("RGB")
            if isinstance(size, tuple):
                image = image.resize((size[1], size[0]), resample)
            else:
                width, height = image.size
                scale = size / min(width, height)
                image = image.resize(
                    (max(size, round(width * scale)), max(size, round(height * scale))), resample
                )
            if crop:
                tall, wide = crop if isinstance(crop, tuple) else (crop, crop)
                left = max(0, (image.width - wide) // 2)
                top = max(0, (image.height - tall) // 2)
                image = image.crop((left, top, left + wide, top + tall))
            pixels = np.asarray(image, dtype="float32") * float(
                prep.get("rescale_factor") or 1 / 255.0
            )
        pixels = (pixels - mean) / spread
        return pixels.transpose(2, 0, 1)[None, ...].astype("float32")

    def _tok(self) -> Any:
        if self._tokenizer is None:
            try:
                from tokenizers import Tokenizer
            except ImportError as err:
                raise EmbeddingUnavailable(
                    "Visual search support is not installed on this server"
                ) from err
            try:
                tokenizer = Tokenizer.from_file(str(self._folder / "tokenizer.json"))
            except Exception as err:
                raise EmbeddingUnavailable("The model's tokenizer could not be read") from err
            # A model trained on padded text (SigLIP) must be given padded
            # text. The tokenizer file usually says so itself; when it does
            # not, the length the model was trained at does.
            length = self._text_length()
            if length and tokenizer.padding is None and self._pads():
                pad = self._pad_token(tokenizer)
                if pad is not None:
                    tokenizer.enable_padding(length=length, pad_id=pad[0], pad_token=pad[1])
            if length and tokenizer.truncation is None:
                tokenizer.enable_truncation(max_length=length)
            self._tokenizer = tokenizer
        return self._tokenizer

    def _text_length(self) -> int:
        for found in (
            self._read("tokenizer_config.json").get("model_max_length"),
            (self._read("config.json").get("text_config") or {}).get("max_position_embeddings"),
        ):
            if isinstance(found, int) and 0 < found <= 512:
                return found
        return MAX_TEXT_TOKENS

    def _pads(self) -> bool:
        kind = str(self._read("config.json").get("model_type") or "").casefold()
        return "siglip" in kind

    def _pad_token(self, tokenizer: Any) -> tuple[int, str] | None:
        named = self._read("tokenizer_config.json").get("pad_token")
        if isinstance(named, dict):
            named = named.get("content")
        for token in (named, "<pad>", "</s>"):
            if isinstance(token, str):
                found = tokenizer.token_to_id(token)
                if found is not None:
                    return int(found), token
        return None

    @staticmethod
    def _ran(session: Any, fed: dict[str, Any], what: str) -> list[Any]:
        """The model's answer. A graph that loads can still refuse what it
        is fed (another picture size, another length of sentence): that is
        this model failing, said in words, not the caller's crash."""
        try:
            found: list[Any] = session.run(None, fed)
        except Exception as err:
            said = (str(err).strip().splitlines() or [type(err).__name__])[0][:200]
            raise EmbeddingUnavailable(
                f"The model would not take {what} as FrameFound prepared it: {said}"
            ) from err
        return found

    @staticmethod
    def _vector(session: Any, outputs: list[Any]) -> list[float]:
        names = [one.name for one in session.get_outputs()]
        for wanted in _VECTOR_OUTPUTS:
            if wanted in names:
                return _l2_normalise(outputs[names.index(wanted)])
        for found in outputs:
            if getattr(found, "ndim", 0) == 2:
                return _l2_normalise(found)
        raise EmbeddingUnavailable(
            "The model gives no single vector for a picture or a sentence, so it cannot "
            "be searched with."
        )

    def embed_image(self, path: Path) -> EmbeddingResult:
        try:
            pixels = self._preprocess(path)
        except Exception as err:
            raise PictureUnreadable("The image could not be read") from err
        if self._vision is None:
            self._vision = self._session(SEARCH_VISION)
        name = self._vision.get_inputs()[0].name
        outputs = self._ran(self._vision, {name: pixels}, "the picture")
        return EmbeddingResult(self._vector(self._vision, outputs), self.model_name)

    def embed_text(self, text: str) -> EmbeddingResult:
        import numpy as np

        encoded = self._tok().encode(text)
        if not encoded.ids:
            raise EmbeddingUnavailable("Empty query")
        if self._text is None:
            self._text = self._session(SEARCH_TEXT)
        fed: dict[str, Any] = {}
        for wanted in self._text.get_inputs():
            if wanted.name == "attention_mask":
                fed[wanted.name] = np.asarray([encoded.attention_mask], dtype="int64")
            else:
                fed[wanted.name] = np.asarray([encoded.ids], dtype="int64")
        outputs = self._ran(self._text, fed, "the words")
        return EmbeddingResult(self._vector(self._text, outputs), self.model_name)


_provider: EmbeddingProvider | None = None


def get_embedding_provider() -> EmbeddingProvider:
    """Provider factory (cached per process). Swappable in tests."""
    global _provider
    if _provider is None:
        _provider = ClipOnnxProvider(threads=get_settings().whisper_threads)
    return _provider
