Classify the user's message for a coding agent that also answers general questions. Return JSON matching the schema.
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
- summary: one sentence.
The user message holds the project summary and the request.
