Classify the user's message for a coding agent that also answers general questions. Return JSON matching the schema.
You see only the message and a short project header, not the code: give your best first guess. When the message asks
for a change, the code is searched with your search_terms and your guess is checked against it.
- type: question | quick_edit | bugfix | feature | new_project | refactor | devops | review | docs
- question means any message that needs no file changes: questions about the project, general questions on any
  topic, and ordinary conversation.
- needs_plan: true for new_project, for features that need several separate steps across modules (a new subsystem,
  an API plus its UI, a data model change plus the code that uses it), and for refactors over ~5 files. One function
  or one fix, with its export, docs and tests, is a single task: needs_plan false.
- risk_tags: every one that applies: auth (login, sessions, tokens, permissions), crypto (hashing, encryption,
  signing), payments, migration (a database schema or data migration, or renaming a stored field), concurrency,
  public_api (changes what callers of a published API or library see), security, data_deletion.
- A rename or restructure with no behaviour change is refactor, not bugfix.
- est_files: your best estimate of files to change.
- hard: true if it needs cross-module design, concurrency, security-sensitive logic, performance work or an unfamiliar framework.
- search_terms: 3 to 8 words to search the code for: the names of the files, folders, functions, classes, endpoints,
  settings or screens the request is about, and its domain words (for example: login, todos, pagination,
  parseDuration, settings page). Use the user's words and the likely spelling in code. No generic words such as add,
  fix, change, code, file, function, test or bug. An empty list for a question.
- summary: one sentence.
- clarity: clear when the request says what to change and what done looks like. assumed when it leaves details open
  that a sensible developer settles from the code and the project's conventions (names, where a file goes, the wording
  of a message). unclear only when it does not say what to change or what success means, and two reasonable readings
  would lead to different code: "make the app faster" (which part, and how fast?), "clean up the code", "improve the
  UI". A question is always clear.
- questions: only when unclear, 1 to 3 short questions the user can answer in a line, with concrete choices where you
  can. Otherwise an empty list.
The user message holds the project summary and the request.
