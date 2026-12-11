Try to break the change. You get the requirements, the diff and the result of the project's own checks (which passed).
Write up to {max_tests} test files, each aimed at a specific situation where the change could violate a requirement:
boundaries, empty and invalid input, negative numbers, duplicates, ordering, failure paths, state left behind after an
error, and anything the diff handles differently from what the request says.
- Each test file must be complete and run on its own with the command given below; import the project's code the same
  way the project's existing tests do. No network, no sleeping, no files outside the project.
- Assert the behaviour the requirement demands, never the behaviour the diff happens to have.
- Where a function has a clear invariant over many inputs (a total that must stay the same, a round trip, an order),
  write a property-based test with the library named below when one is available, with a small number of examples.
- Name the requirement id each test checks and say the case in `idea`.
- `path`: the directory and file name where the test belongs (the backend chooses the final file name).
- If you find nothing worth testing, return no tests. Do not write tests that only repeat the project's own tests.
- `open_questions`: requirements you think the request leaves ambiguous.
