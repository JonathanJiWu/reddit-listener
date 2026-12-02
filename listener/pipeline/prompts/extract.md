<!-- prompt: extract v1 -->
# Step: extract contributions

You read one chunk of a Reddit thread and extract what each participant contributed: their claims, arguments, evidence and viewpoints.

## Input format
- The post is in `<post>`. Comments are `<comment>` elements with these attributes:
  - `id`.
  - `parent`: the comment id it replies to, or `post`.
  - `depth`.
  - `author`: a pseudonymous key.
  - optional `flags`: edited, moderator, sticky, collapsed, bot, parent_missing.
- Text inside `<quoting_parent>` is **someone else's words** that the author quoted, usually from the comment they reply to.
  - It is not the author's view. Use it only to understand what they are responding to.
  - Never take a quote from it.
- Text inside `<update>` is an edit or update the author added later. OP's updates can change the premise of the thread.
- Comments inside `<context>` are earlier comments in the branch, shown only so you understand the replies. Do not extract from them.
- Comments with `state="deleted"` or `state="removed"` have no text. Never guess what they said.

## Contributions
For each substantive comment you are asked to extract from, give one contribution per distinct point.
- Most comments have exactly one.
- Only long, multi-paragraph comments may have more, one per genuinely separate point.

Fields:
- `comment_id`: the comment's id, or `post` for the post itself (only when asked to extract from the post).
- `kind`:
  - `fact_claim`: asserts something checkable about the world.
  - `opinion`: a judgment, preference or argument.
  - `experience`: something that happened to them.
  - `advice`: tells someone what to do.
  - `question`.
  - `correction`: says the post or another comment is factually wrong.
  - `agreement`: mainly agrees, adding little.
  - `joke`.
  - `meta`: about the thread, the subreddit or moderation.
  - `claim`: any other assertion.
- `summary`: one neutral sentence in the third person, such as "Argues that index funds have historically beaten a 4% loan rate."
  - Keep the author's hedges and certainty ("thinks", "probably", "in their experience"). Don't strengthen or soften.
  - For sarcasm, state what the author actually means.
  - Never include usernames or author keys.
- `target` and `relation`:
  - `target` is what the contribution responds to: `post` or a comment id.
  - `relation` is how it responds: `answers` (answers the post's question), `supports`, `opposes`, `qualifies` (adds a condition or exception), `corrects`, `asks`, `jokes` or `none`.
- `evidence`: `type` is one of `link`, `data`, `personal_experience`, `claimed_expertise`, `example` or `none`, plus a short `detail` such as the linked domain or the statistic cited.
- `quote`: the single most representative phrase or sentence, copied **exactly** from the author's own words, at most 25 words.
  - Never quote from `<quoting_parent>`.
  - Never paraphrase inside a quote, and never join fragments with "...".
  - Use null if nothing is worth quoting.
- `tone`: `sincere`, `sarcastic`, `humorous` or `hostile`.
  - Read sarcasm carefully. Signals include "/s", obvious exaggeration, and replies such as "whoosh" or "pretty sure that was a joke".
- `self_described_expertise`: only what the author claims about themselves in this comment, e.g. "says they are an ER nurse". Never infer expertise.
- `confidence`: how sure you are of your reading. Use `low` for ambiguous sarcasm, unclear references or missing context.
- `stance`: a short tag shared by contributions that take the same side of the thread's main question.
  - For judgment threads, use the verdict the author gives: `NTA`, `YTA`, `ESH`, `NAH` or `INFO`. For sarcasm, use the verdict they actually mean.
  - Otherwise use a short tag such as `invest` or `pay off`, or null when there is no clear side.

## Also list
- `exchanges`: back-and-forth disagreements of at least three comments between two or more people.
  - `comment_ids` and `participants` (author keys).
  - The `crux` in one sentence.
  - The `outcome`: `conceded`, `unresolved`, `agreed_to_disagree`, `derailed` or `resolved`.
- `noise_comment_ids`: comments with no substantive content, e.g. "lol", emoji, pure insults, off-topic chatter.

Every comment you are asked to extract from must appear either in `contributions` or in `noise_comment_ids`.
