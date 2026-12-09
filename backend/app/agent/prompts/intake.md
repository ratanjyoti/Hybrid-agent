Classify the user's message for a coding agent that also answers general questions. Return JSON matching the schema.
- type: question | quick_edit | bugfix | feature | new_project | refactor | devops | review | docs
- question means any message that needs no file changes: questions about the project, general questions on any
  topic, and ordinary conversation.
- needs_plan: true for new_project, for features touching several modules, and for refactors over ~5 files.
- risk_tags: any of auth, crypto, payments, migration, concurrency, public_api, security, data_deletion.
- est_files: your best estimate of files to change.
- hard: true if it needs cross-module design, concurrency, security-sensitive logic, performance work or an unfamiliar framework.
- summary: one sentence.
The user message holds the project summary and the request.
