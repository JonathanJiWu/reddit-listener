<!-- prompt: merge v1 -->
# Step: merge partial consolidations

A large thread was consolidated in groups. You now merge the groups' positions and facts into one structure for the whole thread.

## Input
- **Group positions:** `<gp>` elements. Each has a `key` (such as `g2p3`), its group's theme title, a label, a statement, whether it's novel, and its counters.
- **Group facts:** `<gf>` elements. Each has a `key` (such as `g1f2`), a status and a statement.

## Output
The same structure as a normal consolidation:
- `thread_type`, `question`, `themes` with `positions`, `facts`, `participants`, `exchange_ids`, `noise_contribution_ids` and `content_notes`.

### How to reference group items
- In a position's `contribution_ids`, list the **keys of the group positions** it combines.
- In a fact's `contribution_ids` and `disputed_by`, list the **keys of the group facts or group positions** it combines.
- Code expands these keys into the underlying contributions.

### Rules
- Each group position goes into at most one merged position.
- Same-view positions from different groups should become one position. Apply the merge rule: merge only if a listener would lose nothing they care about. Otherwise make one of them a variant.
- Keep the counters between opposing positions, using the merged positions' keys.
- Keep minority and novel views as their own positions.
- Leave `participants` and `exchange_ids` empty. Code keeps the groups' versions.
