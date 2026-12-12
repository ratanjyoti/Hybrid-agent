# ADR 0025: Keep the newest view of each file, and catch re-reads with changing ranges

- Status: accepted
- Date: 2026-12-12

## Context
On 2026-12-12 the owner asked the agent, on the humanize repository, to "add a percentage(value, precision=1)
function ... and add tests". MiniMax M3.1 Flash, the open executor, ran 29 steps and wrote nothing:
- It read `number.py` about 11 times and `__init__.py` about 10 times.
- It used up the 240k token budget (E5) in 6 minutes.
- After a fresh restart it did the same, and then started to download the upstream pull request with `curl`.

There were two causes:
1. **Masking (ADR 0013, C4) keeps only the newest 3 tool results whole.** MiniMax reads 3-5 files in one step, so two
   steps later the files it had just read were hidden. The stub tells the model to run the tool again, so it did.
2. **The loop detector could not see the re-reads.** Each re-read used a slightly different range (offset 1 with
   limit 120, 100, 110...), so no two calls were the same and every call counted as new information. Neither the
   repeat rule nor the no-progress rule fired. ADR 0012's fix (0977b91) also forgets hidden calls, which is right for
   one re-read and wrong for ten.

## Decision
1. **The newest view of each part of each file stays whole** (`compaction.pinned_file_views`,
   `MASK_FILE_KEEP_CHARS` = 24,000 characters, about 6k tokens). Going from the newest result back:
   - a `read_file` result is kept whole when no newer read of the same file covers overlapping lines, until the
     budget is used;
   - a read followed by `write_file` or `str_replace` on the same file is not kept, because it no longer shows the file;
   - all other results (search, bash, list_dir) follow the keep-3 rule as before.

   The executor and planner loops pass this budget. `mask_old_results` without it behaves as before.
2. **Re-read rule in the loop detector:** reading lines of a file that were already read since the last change
   counts as a re-read, whatever the offset and limit. The 4th re-read (`reread_threshold`, the 5th read) is a loop
   (E4).
   - A long file read in parts that do not overlap is not a re-read.
   - A change to files or test results resets the count, and so does compaction.
   - Masking does not reset it, because the newest view is still visible.
   - The rule that counts the same call 3 times is checked first.

## Consequences
- A step costs up to about 6k more input tokens when the model has read several files. In exchange, it no longer
  pays for reading the same file 10 times.
- A model that still re-reads is stopped after about 5 reads and the task goes to the next model, instead of using up
  its whole budget.
