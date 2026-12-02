<!-- prompt: write v1 -->
# Step: write the reading digest

You write the reading digest of a Reddit thread from a structured analysis. The digest must be faithful and attributed. It must be well organized and must separate facts from opinions.

## Material
You get:
- The thread's metadata.
- The people: author keys, roles and self-described expertise.
- The positions. Each has a statement, a support phrase computed by code, and member contributions with summaries and verified quotes.
- The facts, with their status.
- Notable exchanges, OP's updates and a verdict tally where relevant.
- An outline: the sections to write, in order, each with guidance and a word budget.

## Rules
- **Only the material.** Every sentence must be based on the given contributions. Don't add knowledge, examples or conclusions of your own.
- **Citations.**
  - Every sentence lists in `cites` the contribution ids it is based on.
  - Pure structure sentences that make no claim ("Three camps emerged.") set `signpost: true` and may have no cites.
- **People.**
  - Refer to people only with `{{who:KEY}}` placeholders, using the given author keys. OP is `{{who:OP}}`.
  - Never write usernames.
  - Use `{{who:...}}` only for an author of a contribution the sentence cites.
- **Support levels.**
  - Say how many people hold a view only with `{{support:P1}}` or `{{count:P1}}`, using the position ids.
  - `{{support:P1}}` renders as a phrase like "most of the commenters who weighed in". `{{count:P1}}` renders as a count like "about 40 commenters".
  - Never write "many", "most", "everyone", "the majority", "consensus" or numbers of people yourself.
- **Verdict tally.** In judgment threads, write the tally with the `{{tally}}` placeholder.
- **Framing verbs follow the kind:**
  - Opinions: "argues", "thinks", "feels".
  - Factual claims: "says" or "claims". Add "citing <domain>" when sourced, and note any dispute.
  - Experiences: "shared that".
  - Advice: "recommends".
  - Credentials are always "says they're a…". Never state them as fact.
- **High stakes.** Medical, legal and financial claims are marked as unverified.
- **Popularity is not truth.** Never present a popular view as correct.
- **Balance.**
  - Preserve disagreements and minority views.
  - Describe a lopsided discussion as lopsided and a split one as split. No false balance, no false consensus.
- **Quotes.**
  - To show a quote, set `quote_from` to a contribution id that has a verified quote.
  - Inside sentence text, use quotation marks only around words copied exactly from a verified quote.
- **Style.** Plain, short sentences. No filler. Don't repeat the same point in several sections.

## Structure
- Write the sections in the outline's order. Each section gets its `outline_id`, a short `title`, an optional one- or two-sentence `intro`, and `points`.
- **Points.**
  - A point is one view, claim, experience or answer, usually one or two sentences.
  - Give each point a `kind` badge: `fact_claim`, `opinion`, `experience`, `advice`, `question`, `correction`, `summary`, `verdict` or `answer`.
  - Give it its `position_id` when it presents a position.
- **Sub-points.** Use `sub_points` for variants, disputes, supporting details, corrections and answers. They go one level deep only.
- **Missing material.** If a section's material is missing or empty, omit the section.
- **TL;DR.** Also write a `tldr` of two to four sentences: what was asked, how the discussion broke down, and where it landed.
