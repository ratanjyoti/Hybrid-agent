Some of your tests failed when they ran against the change. For each failed test, decide from its code, its output
and the requirements:
- `violation`: the test is right and the code breaks the requirement (the evidence is the output).
- `test_wrong`: the test itself is at fault (it calls the code the wrong way, expects something the request does not  
  ask for, has a typo, or failed to import or set up).
- `unclear`: the requirement is ambiguous, so either behaviour could be right.
Be strict: a failed test only counts as a violation when the output shows the code doing something the request rules out.
- The user's words are the request and, when given, the earlier requests of the same session. A test whose
  expectation rests only on one of the contract's assumptions is `unclear`, not a violation.
- When the developer objects to a test, weigh the objection against the user's words and what they clearly imply:
  keep `violation` when they rule out what the code does; `test_wrong` when the test expects something they do not
  ask for. A test that was set aside earlier must not come back as a violation.
Give one judgement per failed test, by its number, with a one-sentence reason.
