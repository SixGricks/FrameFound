# A local model for the chat panel, with Claude when it is needed — report

> **Status.** Research only, 2026-12-16. Nothing is built and nothing here
> has been run on the mini. Asked for by the operator: "consider if a local
> AI model could run the chat and only call for Claude when necessary."
> The roadmap entry is in [roadmap.md](roadmap.md); the panel as it stands
> is in [chat.md](chat.md).

## The short answer

**Yes, for part of what the panel does, and not as a silent switch.**

- A local model can answer the **look-up questions**: what have we got,
  where is it, what was said, what is still processing. Those are one or
  two read-only tool calls and a short answer.
- It should **not** be trusted with the long jobs: a rough cut or selects
  from a brief, judging pictures against each other, deciding two hundred
  tags. Those take many tool calls in a row, and that is where every small
  model falls off (figures [below](#what-a-small-model-is-bad-at)).
- **"Only call Claude when necessary" has no reliable automatic test.** A
  small model does not know when it is wrong. So the recommendation is a
  local conversation that hands over to Claude **by fixed rules and by a
  button**, and that asks before anything is sent, because a hand-over
  both spends money and sends the conversation to Anthropic.
- **If the aim is cost, there is a cheaper first step that needs no
  building:** the panel's default is Claude Opus 5.5, and Claude Haiku 5.5
  is already offered on the Security page at one fortieth of the price to
  read. Try that first; see [Three ways to do it](#three-ways-to-do-it).
- **If the aim is that nothing leaves the building,** only a local model
  does that, and it is worth building for that reason alone.

**The operator's answer, 2026-12-16: the aim is to save money.** Privacy
is not the driver. So the order is the cheap Claude first, and a local
model only if what is still being spent afterwards justifies building it.

## How the chat works today

Read from the code on `main`, 2026-12-16.

- **One loop, one provider.** `chat/engine.py` sends the conversation to
  the Claude API (`chat/claude_stream.py`, Anthropic's SDK), runs the
  tools Claude asks for, and repeats, up to 12 requests a question.
- **The tools are the connector's.** The 24 tools in
  [mcp.md](mcp.md#what-claude-can-do) run in-process, plus two of the
  panel's own (`local_cut_draft`, `start_folder_review`). The
  instructions and tool list are about 7,000 tokens, sent with every
  request.
- **Five tools ask first** (`tools.CONFIRM_FIRST`); the rest run at once.
- **The request is Claude-shaped.** Adaptive thinking, an effort setting,
  three cache breakpoints, a refusal check, a per-request budget check
  against a price table (`ai/spend.py`).
- **A conversation keeps the model it began on.** What Claude wrote,
  thinking included, is stored and re-sent byte for byte, and cannot be
  handed to another model as it is.
- **The model is a setting.** Security → Claude → Chat model offers every
  model with a price that takes the panel's kind of request. Today that
  is Opus 5.5 (default), Opus 5, Sonnet 5.5, Sonnet 5, Haiku 5.5 and
  Fable 5.1.
- **The local models already talk to the panel**, one way: Claude can ask
  the local Editor for a draft cut and the Looker for a folder review.

What the local side offers, and what it does not:

- One model server on loopback with an OpenAI-style chat API, managed
  runtimes (MLX-VLM first, llama.cpp second), a publisher rule, a memory
  gate and budgets of 16 GB by day and 24 GB overnight on a 32 GB mini
  shared with Premiere ([local-models.md](local-models.md), ADR-0023).
- **The model server refuses tool definitions.** Its list of permitted
  request keys (`local_models/server.py`, `ALLOWED_KEYS`) has no `tools`,
  and the only roles are system, user and assistant. That is deliberate:
  a runtime is given only what FrameFound chose. The Looker and Editor
  answer with validated JSON instead.
- **One model is loaded at a time**, unloaded after five minutes idle,
  and a swap costs "a load of tens of seconds" (ADR-0023). A chat
  question asked while the Looker is reviewing a folder would have to
  wait, or push the review aside.

## What a small model is bad at

Figures checked 2026-12-16. All are the makers' own or a guide's, on
harnesses that differ, so they rank nothing; they show the shape.

- **One call is fine; a chain is not.** On the Berkeley function-calling
  table an older 32B model scored 82% on single calls and 48% across
  several turns. Every guide read says the same in words: well-scoped
  tools work, long plans still favour a large model.
- **Every tool costs attention.** The whole tool list is read on every
  turn. Twenty-six tools with long descriptions is a lot for a model of
  this size; the advice is to offer only the tools the job needs.
- **Small models break the format.** They wrap JSON in prose, leave
  quotes off numbers (Gemma 4 does this), or write the tool call as text.
  The runtime has to parse the call, and in April 2026 MLX-LM's own
  server was still failing on Gemma 4's tool calls.
- **They do not know when they are wrong.** No source offers a
  self-reported confidence that is good enough to route on.

For scale, on the makers' own figures for the task benchmark Tau2: Gemma 4
26B scores 68% and Gemma 4 31B 77%. Those are airline and retail desk
tasks, not a catalogue; nothing says how either does on FrameFound's
tools until it is measured here.

## Which models could do it

The ground rules already agreed apply (ADR-0026): no model from a Chinese
lab or built on one, a licence that allows commercial use, the publisher
rule, the memory gate. That removes most of the models the guides put
first for tool calling this month (the Qwen 3.5 and 3.6 families and
GLM-4.7), which is worth knowing before reading any "best local model"
list.

What is left, sized at 4-bit (sizes from a guide dated 2026-10-06, except
where measured on the mini):

| Model | Maker / licence | In memory | Fits by day (16 GB)? | For chat |
|---|---|---|---|---|
| **Gemma 4 12B** | Google / Apache 2.0 | 9.2 GB measured on the mini | Yes | **Already installed as the Editor.** Tool calling is built in. No benchmark figure found at this size. The cheapest thing to try first |
| **gpt-oss-20b** | OpenAI / Apache 2.0 | about 12 GB | Yes, with nothing else loaded | Made for tool use and structured output. Text only: it cannot be shown a picture. Needs its own tool-call format handled by the runtime |
| **Gemma 4 26B-A4B** | Google / Apache 2.0 | about 14.6 GB | Barely; leaves 1.4 GB | Tau2 68% (Google's figure). Reads pictures. Too close to the daytime budget to plan around |
| **Granite 4.2 8B** | IBM / Apache 2.0 | about 5.4 GB | Yes, beside the Looker | The small one. BFCL 52, the weakest here |
| **Ministral 3 14B** | Mistral (France) / to check | about 8.2 GB | Yes | Not a US maker; the operator would add it to the makers list. No figure published |
| **Gemma 4 31B** | Google / Apache 2.0 | about 18 GB | **No, overnight only** | Tau2 77%. Useless for a chat that is used by day |

So the realistic candidates are **Gemma 4 12B** (it is there) and
**gpt-oss-20b** (it was built for this). Neither has a trustworthy
published score for this kind of work, and speed on the mini is unknown:
the only Gemma 4 speed found (85 tokens a second) is from a 192 GB M3
Ultra. Reading 7,000 tokens of instructions before the first word is the
figure to measure first; a runtime that keeps the instructions cached
between turns matters more than writing speed.

## Three ways to do it

**A. A cheaper Claude for everyday questions.** No building.

- Set Chat model to Haiku 5.5: $0.10 a million tokens read and $0.50
  written, against $4 and $20 for Opus 5.5 (Anthropic's price list,
  2026-12-16; the same figures are in `ai/spend.py`). chat.md puts a
  first question on Opus at about five cents and a follow-up at a cent or
  two, so on Haiku they are fractions of a cent. One caution: over
  100,000 tokens in one request Haiku 5.5 costs five times as much, and
  `spend.py` does not know that yet, so a long conversation would be
  under-counted against the budget.
- A further step, small to build: Anthropic's **advisor tool** (beta)
  lets Haiku consult Opus part-way through a hard answer, billed for the
  consultation only. That is "only call the big model when necessary",
  decided by the model, inside one request.
- It answers cost. It does **not** answer privacy: everything still goes
  to Anthropic.

**B. A local conversation, handed to Claude on request.** The shape to
build if a local model is built at all; second in line now that the aim
is cost.

- A fourth role on the AI models page, **Chat**, beside Looker, Editor
  and Speaker. The same rule, gate and budgets.
- A conversation is started as local or as Claude, and says which at the
  top. A local one has a short tool list: the read-only look-ups
  (`overview`, `list_tags`, `find_media`, `search_media`, `get_media`,
  `get_transcript`, `get_scenes`, `find_shots`, `recent_cuts`,
  `processing_status`, `review_queue`). No tool that changes anything,
  spends anything or builds a timeline, and no pictures at first.
- **Hand to Claude** is a button on the conversation, and the local
  model is told to suggest it when asked for something outside its list.
  Pressing it shows what will be sent and that it spends from the
  budget, and sends nothing until Send is pressed: the same pattern as
  "Ask Claude to review" on a cut. Claude gets the conversation so far as
  plain text and carries on with the full tools. It is one-way; a
  conversation does not go back to local.
- The local side is honest about what it is: every answer is marked as
  the local model's, costs nothing, and goes on no ledger.

**C. Automatic routing: local first, Claude when the rules say.** Later,
if at all.

- Rules, not a trained router. The routers in the research papers are
  trained on thousands of labelled questions; one studio's chat will
  never have those. The working examples at this scale use fixed rules
  and "when in doubt, go to the cloud".
- The rules that can be checked without trusting the model: the question
  needs a tool outside the local list; the local model's tool call failed
  validation twice; it took more than a set number of steps; the
  operator's next message is a complaint or a repeat.
- Even then **an escalation asks first** unless the operator has ticked
  "hand over without asking" for that conversation. Otherwise a question
  typed into a conversation labelled local could leave the building
  because a model stumbled, which breaks the promise in
  [chat.md](chat.md#what-leaves-the-building).

## What B would take to build

Sizes are guesses. In order:

1. **Measure first, on the mini. Small, no product change.** An ops
   command replays the opening questions of conversations already stored
   (Claude's first tool call is the known answer) against a local model
   and reports, with counts and denominators: did it pick the same tool,
   were the arguments valid, how long to the first word, peak memory.
   This is the Compare page's rule (ADR-0024): agreement with decisions
   already made, not "quality". It needs real conversations to exist, and
   chat.md says the panel had not been run against the real API when it
   was written. If the scorecard is poor, stop here.
2. **Tool calls through the model server. Medium.** Either let `tools`
   and the tool role through for runtimes that parse them, or keep the
   server as it is and have the model answer in validated JSON ("call
   this tool with these arguments" or "say this"), as the Looker and
   Editor do. The second is more work in FrameFound and depends on no
   runtime's parser; it is the safer start. ADR to draft.
3. **A second provider in the chat engine. Medium to large.** The loop,
   the tool runner, the confirm rule, Stop and the event stream stay. The
   request builder, the stream reader and the stored-turn format are
   Claude's today and need a seam. The budget check is skipped and said
   to be skipped.
4. **The Chat role, the local conversation and Hand to Claude. Medium.**
   Web and server. Where the install cannot run models (the containers),
   none of it is offered, as with the draft tool.
5. **Sharing the Mac. Small, but decide it.** A chat question while the
   Looker or Editor is working: wait, or say "the local model is busy
   until about …, ask Claude instead?". Never interrupt a review.

## Risks

- **It may simply be worse**, and a chat that is wrong one time in four
  is worse than no chat. Step 1 exists to find that out for a day's work.
- **The saving may be small.** On the docs' own estimate a Claude
  question costs cents. If the month's `chat` spend on the ledger is a
  few dollars, option A removes most of it and B is justified only by
  privacy and by working when Anthropic is unreachable.
- **Speed.** A model that has to load (tens of seconds) and then read
  7,000 tokens before answering feels broken beside Claude. A shorter
  tool list helps; it has to be measured.
- **Memory.** By day there is room for one model. A Chat model of 9 to
  12 GB cannot sit beside the Looker's 6 GB under 16 GB, so chat and
  looking take turns.
- **Two behaviours to keep honest.** Every change to the tools has to be
  right for a strong model and a weak one. A short local tool list keeps
  that small.
- **The field moves monthly.** The table above will be stale by the time
  this is built. The Chat role takes any model the page can install, so
  the choice is not baked in.

## Recommendation

In this order, because the aim is to save money (the operator,
2026-12-16):

1. **Now, no code:** note the month's `chat` spend on the Security page,
   then set Chat model to Haiku 5.5. That alone should cut what a
   question costs to a fraction. Use it for a week or two and note where
   its answers fall short of Opus.
2. **One small pull request:** teach `ai/spend.py` Haiku 5.5's dearer
   rate above 100,000 tokens, so the budget stays true on a long
   conversation.
3. **If Haiku falls short on the hard jobs, one small to medium pull
   request:** the advisor tool, so Haiku asks Opus only when it needs to,
   or failing that an "Ask Opus" button that starts the hard question on
   the bigger model.
4. **Then look at the ledger again.** A local model can only save what
   is still being spent. If chat costs a dollar or two a month on Haiku,
   stop: the measuring and building in B would cost more of the
   operator's time than they could ever return. If it is still a real
   sum, do the measurement (step 1 of B) with Gemma 4 12B and
   gpt-oss-20b, and build B only on a good scorecard.
5. **C only after B has been used for a while,** with its own figures on
   how often the operator pressed Hand to Claude.

## Sources

Read 2026-12-16.

- Anthropic, price list: <https://platform.claude.com/docs/en/about-claude/pricing>
- Anthropic, the advisor tool: <https://platform.claude.com/docs/en/agents-and-tools/tool-use/advisor-tool>
- Google, function calling with Gemma 4: <https://ai.google.dev/gemma/docs/capabilities/text/function-calling-gemma4>
- VDF, best local models for agents and tool calling (2026-10-06; sizes
  and the makers' benchmark figures): <https://vdf.ai/blog/best-local-llm-for-agents-tool-calling/>
- Locul, best local models by memory (updated 2026-12-15): <https://locul.ai/blog/best-local-llm>
- MLX-LM issue 1125, Gemma 4 tool calls failing in its server (2026-04): <https://github.com/ml-explore/mlx-lm/issues/1125>
- Gemma 4 on Apple silicon, speeds and tool-call parsing (one author's
  figures): <https://dev.to/raullen_chai_76e18e9705b0/gemma-4-on-apple-silicon-85-toks-with-a-pip-install-299a>
- A rule-based router between a local model and Claude, one month in
  production: <https://dev.to/lokyfour/hybrid-llm-routing-ollama-claude-api-without-quality-degradation-5e5b>
- A hybrid local and cloud architecture guide (rules, fail closed on
  private data): <https://www.sitepoint.com/hybrid-cloudlocal-llm-the-complete-architecture-guide-2026/>
