Write the correctness contract for this task: numbered requirements that must be true after it is done.
- Describe behaviour (inputs, outputs, state, errors), not how the code should be written.
- Cover what the request says and what it clearly implies: edge cases, invalid input, what must stay unchanged, and
  what happens when an operation fails (for example: a rejected transfer changes no balance).
- Keep each requirement short and checkable by a test. At most 8; ids R1, R2, ...
- `assumptions`: anything the request leaves open that you had to decide (for example "negative amounts are rejected").
  Requirements built on an assumption must say so.
- `testable: false` only when the task has no behaviour a test can check (documentation, comments, config, styling).
- When earlier requests of the same session are given, the request builds on them: what they ask still holds unless
  the request changes it. Take ranges, formats and names from them; never assume against them.
You see the request only, not the code: that is on purpose.
