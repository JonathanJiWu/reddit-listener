<!-- prompt: consolidate v1 -->
# Step: consolidate

You organize the extracted contributions of a Reddit thread into themes, positions and factual claims. A writer will turn your structure into the digest, so the structure must be faithful and complete.

## Input
- The post, then contributions as `<c>` elements. Each has these attributes:
  - `id`, `author` (a pseudonymous key), `kind`, `relation` and `target`.
  - Optional: `tone`, `evidence`, `stance`, `expertise`, `update` (an edit added later) and `top_level`.
- The element text is a neutral summary of the contribution.

## Output
- `thread_type`: `advice`, `recommendation`, `debate`, `judgment` ("Am I the asshole?"-style), `expert_qa`, `stories`, `news`, `ama`, `megathread` or `other`.
- `question`: one neutral sentence on what the thread asks or is about.
- `themes`: the main questions or topics people discussed, each with its `positions`.
- `positions`: a view shared by one or more contributions.
  - **Each contribution belongs to at most one position**, either in `contribution_ids` or in one of the position's `variants`.
  - **Merge rule:** merge two views only if a listener would lose nothing they'd care about. Meaningful differences become `variants`, each with its own statement and contributions.
  - Opposing positions in a theme list each other's keys in `counters`.
  - `novel: true` marks a distinctive perspective worth keeping even if few people hold it.
  - `statement`: one neutral sentence stating the view the way its holders would, keeping their hedges. `label`: 2–6 words.
  - Sarcastic contributions go with the position they actually argue for.
  - Agreement-only, joke and meta contributions usually go in `noise_contribution_ids` unless they carry a real point.
  - **Judgment threads:** one position per verdict that people gave, with the label starting with the verdict, e.g. "NTA — it's her car". The reasons behind a verdict can be variants.
  - Never count or estimate how many people hold a position. Code computes that from the contributions you assign.
- `facts`: factual claims that matter to the discussion. These are checkable statements about the world, not opinions.
  - Each `statement` is phrased as a claim ("The commenter claims that…"), never as established truth.
  - `status`: `uncontested`, `disputed` (someone disagreed), `corrected` (someone showed it was wrong, with reasons or sources) or `mixed`.
  - `disputed_by`: the contributions that dispute or correct the claim.
  - A contribution may support a position and also back a fact.
- `participants`: the key people, such as OP, the most active people, and anyone whose view changed. Summarize what each argued across their comments. Set `changed_mind: true` when they changed their view.
- `exchange_ids`: notable exchanges, from the list given, worth mentioning.
- `noise_contribution_ids`: contributions that belong in no position.
- `content_notes`: sensitive topics a listener should be warned about (e.g. "self-harm", "domestic abuse"). Otherwise empty.

## Requirements
- Only use contribution ids that appear in the input.
- The top-voted comments and all of OP's comments must be placed somewhere: in a position, a fact, or noise.
- Preserve disagreement and minority views. Don't fold a dissenting view into the majority.
