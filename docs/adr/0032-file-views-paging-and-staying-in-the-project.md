# ADR 0032: Keep partly covered file views, count re-reads by share of lines, and keep the executor in the project

- Status: accepted
- Date: 2026-12-14
- Changes: ADR 0025 (which file views stay whole; the re-read rule; `MASK_FILE_KEEP_CHARS`), executor prompt rule 7.

## Context
On 2026-12-14 the owner asked the app, on the humanize repository, to "add a function `percentage(value, precision=0)`
to `src/humanize/number.py` ... export it from the package and add tests". This is the task of ADR 0025.

MiniMax M3.1 Flash (open executor) wrote nothing:
- **Run 1.** It read `number.py` in parts and `tests/test_number.py` whole. After 10 steps the loop detector stopped it:
  "number.py was read 5 times and nothing changed" (E4).
- **Run 2.** E4 first restarts on the same model, so a second MiniMax run started. It downloaded the published package
  from PyPI to look for `percentage`, then tried the source package. That command hung until its 120 s limit, and the
  owner pressed Stop.

The run 1 reads of `number.py`, as shown to the model, and what the code made of them:

| Step | Lines | Counted as | Why |
|---|---|---|---|
| 1 | 251-604 | new | |
| 4 | 1-100 | new | the task pack, which held the start of the file, had been hidden |
| 5 | 100-349 | re-read 1 | it shared line 100 with the read before |
| 6 | 350-614 | re-read 2 | forced: the 100-349 read overlapped the 251-604 view, so masking hid all of it, 350-604 too |
| 7 | 1-100 | re-read 3 | a real re-read |
| 10 | 101-350 | re-read 4, loop | a real re-read |

The three causes:
1. **Overlap hid whole views.** A view that any newer read overlapped was hidden whole, even the lines no newer read
   showed.
2. **Any overlap counted as a re-read.** Paging whose parts share one edge line counted, and so did a read that masking
   had forced.
3. **The file budget was too small.** As sent, `number.py` came to 20,080 characters, `test_number.py` to 12,053 and
   `__init__.py` to 1,245: about 33,000 in all. The 24,000-character budget hid the test file at step 3.

The PyPI detour is the third time the model looked for code outside the project. ADR 0025 saw `curl` of the upstream
pull request, and ADR 0031 saw reads in site-packages. The model also looked in `/workspace` and found the main
checkout (`repo`), so it ran `cd repo` from the worktree, which failed twice.

## Decision
1. **A view stays pinned unless newer views show every one of its lines** (`compaction.pinned_file_views`, with a new
   helper `covered_lines`). Partly covered views stay, within the budget.
2. **A read is a re-read when at least half of its lines were read before** since the last change
   (`loopdetect._reread`). Paging with a shared edge line is not counted. ADR 0025's offset-1 re-reads still are,
   because they repeat nearly all their lines.
3. **`MASK_FILE_KEEP_CHARS` goes from 24,000 to 40,000 characters** (about 10k tokens), which holds a source file and
   its test file of this size.
4. **Executor prompt rule 7** says that the project's files are in the project root, where commands start, and that
   other folders under `/workspace` are not the model's. It also says not to download the project, its published
   package or its upstream source to look at them.

The E4 restart on the same model (ADR 0013) is unchanged. Its loop here was caused by causes 1 to 3, which a restart
does not fix. With them fixed, a restart is a fair second try again.

## Consequences
- **Bigger steps.** A step can carry up to about 4k more input tokens when the model has read several files. In run 1
  steps were 10k to 17k tokens, so the 240k open-executor budget still allows more than 12 steps. Each re-read avoided
  saves a whole file's tokens on every later step.
- **Duplicate lines.** A partly covered view can show some lines twice, until the budget hides the oldest views.
- **Replay.** Under these rules, the run 1 reads count 3 re-reads, not 4, so E4 does not fire. Every file the model
  read stays visible.
- **Tests:**
  - `test_lean_tokens.py`: partly covered views stay, the live source and test file fit the budget, and
    `covered_lines`. The test "a newer read of the same lines replaces a view" now uses a read that covers all of it.
  - `test_agent_parts.py`: parts sharing an edge line are not re-reads; the replay of the live reads.
