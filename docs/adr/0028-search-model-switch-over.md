# ADR-0028: A new search model is filled in beside the old one and switched to when complete, with a way back

- Status: Accepted in part (2026-12-13: the test, the background fill, and the switch for search and "more like this" are built; tagging is not switched, and the built-in vectors are always kept up to date. See the roadmap entry of that date for the three departures). The vectors are kept in a table of their own, `frame_vectors`, where this text says "column"
- Date: 2026-12-12

## Context
Visual search uses CLIP ViT-B/32 from 2021 through ONNX Runtime
(ADR-0017), hard-coded in `ai/embeddings.py`; the `vision_model` setting
is read by nothing. ADR-0017 chose it for a processor without AVX that
has since been retired, and said the choice should be revisited on real
footage. `data-model.md` already says how: a vector column for each model
family, filled by a background re-embed, so old and new can coexist.
Frames, photographs, tag prototypes and the text side of search all hold
vectors from the one model, and vectors from different models cannot be
compared.

## Decision
- **The search model is a role on the AI models page** (ADR-0026), chosen
  from installed search models. The dead `FRAMEFOUND_VISION_MODEL` setting
  is removed.
- **A model is chosen by a test on the owner's catalogue.** Queries are
  approved tags and captions; the score is whether the right items come
  back in the first 10 and 20, with the time to embed 1,000 images and
  the size of the index. Because some approved tags began as a suggestion
  from the present model, the report separates queries from hand-typed
  tags from the rest.
- **Switching is three states, stored in the database.** *Filling*: a new
  vector column and index for the model family is filled in the
  background, overnight first, and the page shows progress and the
  estimate it gave before starting. *Ready*: every frame, photograph and
  prototype has a vector in the new column; the owner presses Switch (or
  it switches by itself, if they chose that at the start). *Active*:
  search and tagging read the new column. New files are embedded with
  both models while filling, and with the active one after.
- **A way back.** The old column and its index are kept after the switch
  until the owner removes them from the page. Files that arrive after the
  switch are embedded by the active model only, so the old column falls
  behind; the page shows by how many files. Switching back therefore goes
  through the same states as switching forward: the old column is first
  filled for what it is missing (*Filling*, then *Ready*), and only then
  does search read it. It is never switched to while incomplete, because
  a frame without a vector in the column being read does not appear in
  search at all. An owner who wants an instant way back for a trial
  period can choose "keep both up to date" at the switch, which embeds
  new files with both models until they turn it off. Nothing is dropped
  by a migration.
- **Search never mixes models.** A query is embedded by the active
  model's text side and compared only with that model's column.
- ONNX Runtime stays the default runtime, with the CoreML provider on
  the Mac and CUDA on an NVIDIA host where the model's export allows;
  the processor path remains for Docker.

## Alternatives considered
- **Re-embed in place.** Search would be half one model and half another
  for the days it takes, and there would be no way back.
- **Pick the newest model on its published scores.** Those are measured
  on web photographs, not on golf-course drone footage and barns.
- **Keep both indexes and blend the results.** Twice the storage and
  embedding time for good, and a ranking nobody can explain.

## Consequences
- For a while the catalogue holds two sets of vectors; the estimate
  before starting gives the size.
- Larger models have larger vectors (768 to 1,152 against 512), so the
  index grows and a query costs a little more.
- Everything that stores a vector must be listed and rebuilt in the
  switch: frames, photographs, tag prototypes, "similar"
  lookups. Missing one is the main risk, and the Ready state exists to
  count them.
- The owner can compare the two in the page before switching, on their
  own searches.
- The way back is quick only while both models are kept up to date,
  which costs twice the embedding time for new files; otherwise it takes
  as long as the files added since the switch take to embed.
