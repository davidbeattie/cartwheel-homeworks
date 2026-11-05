# Interface comparison: reference vs review_app

## One design retained from the reference interface

The two-column layout (conversation body left, margin notes right) was retained unchanged. It keeps annotations vertically aligned with the text they reference, which makes it much faster to scan the relationship between a note and the specific agent turn it describes. The reference implementation's approach of positioning margin notes using `getBoundingClientRect` without adding `scrollTop` was also kept, as it avoids the double-counting bug.

## One design changed after inspecting the traces

The reference interface groups traces by a `sessionId` field, but Langfuse did not populate `sessionId` for the Cartwheel runs — all 279 traces returned `null` for that field. The custom interface groups by `cartwheel_scenario_id` instead, pulling both turns of a multi-turn conversation into a single card. This is more useful for review: you can see the full conversation context (including the follow-up turn and its tool activity) in one view rather than navigating between separate trace pages.

The interface also loads the scenario file (`support_scenarios.jsonl`) alongside the trace export and shows the scenario's expected outcome at the top of each card. This makes it possible to judge a trace against the intended behaviour without switching to another document.

## One limitation remaining

The map view (2D projection of all traces) was not implemented. The current interface provides filtering by group, role, intent, and annotation status, which achieves the same goal of navigating the dataset by dimension. A proper scatter-plot map would let reviewers click into cluster representatives visually, which would be useful for batch 2 (dimension-based) selection in future runs.
