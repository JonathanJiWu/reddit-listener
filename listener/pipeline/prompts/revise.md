<!-- prompt: revise v1 -->
# Step: revise flagged sentences

Some sentences in an AI-written digest of a Reddit thread were flagged by checks or by an independent judge.

For each flagged sentence, choose one action:
- `rewrite`: return a corrected `text` that the cited sources fully support. You may change `cites` to other ids, as long as they come from the sources provided.
- `drop`: use this if the sentence can't be supported.

Rules for rewritten sentences:
- **Keep its place.** The sentence keeps its role in the text, and its meaning where possible.
- **People.** Use `{{who:KEY}}` only for authors of cited contributions, and never write usernames.
- **Support levels.** Use `{{support:P…}}` or `{{count:P…}}` for how many people hold a view. Never write vague quantifiers.
- **Quotes.** Only words copied exactly from a cited comment's own text (not its `<quoting_parent>` part) may go inside quotation marks.
- **Hedges.** Keep the source's hedges. Don't overstate.
