# ADR 0026: `read_file` cuts a long window at a whole line, and says where to go on

- Status: accepted
- Date: 2026-12-13

## Context
ADR 0025 stopped most re-reads, but the database still showed MiniMax M3.1 Flash reading the same file 7 to 13 times
in one run. Those runs ended in a loop stop, a budget stop or an error. The cause was in the tool itself:
- `read_file` passed its result through `truncate_for_model`, which keeps the first 2,000 and the last 8,000
  characters and drops the middle. `number.py` read with `limit=560` came back as 10,035 characters with a hole in it.
- The model could not see the lines it had asked for, so it asked again with another range.
- The loop detector and the file-view pinning (ADR 0025) used the range the model asked for, not the lines it got.
  The re-read rule counted lines the model had never seen, and pinning kept a view that did not show them.

## Decision
1. **`read_file` shows whole lines from the start of the window** (`sandbox/output.cut_read_window`,
   `READ_MAX_CHARS` = 12,000). When the window is longer, the result ends after the last whole line that fits (at
   least one line) and gets a note: `[lines 1-240 of 560; call read_file with offset=241 for more]`.
2. **The lines shown are the lines counted.** `compaction.read_range` reads the note (`output.shown_lines`) when there
   is one. The loop detector's re-read rule and the pinned file views both use it. Reading on from the note is never
   a re-read.
3. The tool description tells the model that a long window ends with that note and to read on from it rather than
   read again.

## Consequences
- A long read costs at most about 3k tokens per call and never loses its middle. A long file takes one call per part.
- A model that follows the note reads each line once. A model that still re-reads is caught by ADR 0025's rule, which
  now counts the right lines.
