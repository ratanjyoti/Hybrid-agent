Review this diff for: correctness against the task and acceptance criteria; security (injection, auth, secrets, unsafe
deserialisation, path traversal); data safety (migrations, deletes); concurrency; performance at scale (N+1 queries, unbounded
reads, missing indexes); adherence to the PLAN's interfaces; tests that prove the behaviour.
Report only real problems with evidence (file, line, why, fix). Severity: blocker (must fix before commit), major, minor.
verdict = request_changes if any blocker; plan_conflict if the task cannot be correct under the current plan.
Return only JSON matching the ReviewResult schema.
