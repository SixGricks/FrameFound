# ADR-0026: One publisher rule, one licence check and one memory gate for every kind of model

- Status: Proposed
- Date: 2026-12-12

## Context
ADR-0023 put Looker and Editor models behind three publisher lists
(makers, converters, blocked; `local_models/policy.py`), a preflight, and a
memory gate with a daytime and an overnight budget. Two kinds of model sit
outside all of that. Whisper is downloaded by faster-whisper on first use,
and the CLIP search model by `ai/embeddings.py`, each from a publisher
nobody approved on the page (`Systran`, `Xenova`). Neither is counted by
the memory gate, which was harmless while both ran on the processor.

Three planned items (roadmap, 2026-12-12) add more: speech-to-text on the
Apple GPU, a new search model, and text-to-speech. The owner's rules for
them are the rules already in force for the Looker and Editor: no model
from a Chinese lab or built on one, a licence that allows commercial use,
and room left for Adobe on a 32 GB Mac.

## Decision
Every model FrameFound downloads or runs, of any kind, goes through the
same three checks.

1. **Publisher.** `policy.judge` decides, with the lists the AI models
   page already edits. The chain it reads is extended from "what was this
   converted from" to "what was this fine-tuned from, initialised from or
   assembled out of", as far as the model card and its declared base
   models say. It still fails closed: a chain it cannot read in full is
   refused. Where a model's parts are named only in prose (a README's
   acknowledgements), the page shows them and the owner decides before
   the maker is approved; the rule cannot read prose.
2. **Licence.** The preflight reads the licence the repository declares
   and sorts it into allowed for commercial use (MIT, Apache-2.0, BSD,
   CC-BY with a credit line recorded), refused (non-commercial,
   research-only, no licence), or unknown, which is refused until the
   owner reads it and says so. The answer and its date are stored with
   the model.
3. **Memory.** A model that runs on the Apple GPU, or on an NVIDIA card
   shared with another model, asks the existing gate before it loads and
   is scheduled by the existing budgets and overnight window. A model on
   the processor is not gated but states its peak memory in its
   "Try it on a sample" result.

Model kinds become a field on the installed model (`looker`, `editor`,
`speech_to_text`, `search`, `speaker`), each with its own role on the
page. The models in use today are brought under the rule in place: their
publishers are proposed to the owner as makers and converters, and
nothing is re-downloaded.

## Alternatives considered
- **A separate, simpler list for each new kind.** Three places to keep the
  blocked list in step, and the first one forgotten is the hole.
- **Leave Whisper and CLIP outside, as now.** They are the two models every
  file passes through; a rule that skips them is not the rule the owner
  stated.
- **Detect a model's origin automatically.** Not possible in general.
  Declared base models can be read; prose cannot. Saying so on the page
  is more honest than a check that looks complete.

## Consequences
- Adding a speech or search model is the same act as adding a Looker.
- Some models the owner wants will be refused until a maker is added;
  that is the rule working, and the page says which list to edit.
- Models without declared lineage need a person to read the README once.
- `faster-whisper`'s and the embedding provider's own download paths are
  replaced by the model manager's, pinned to a revision as the others are.
