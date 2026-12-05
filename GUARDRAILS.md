# Guardrails

Rules learned from reviews: each one stands for a mistake that was made more than once. Keep the list
short; sharpen a rule rather than adding a second one.

- Every heuristic (a lexer, a pattern, a detector) gets tests on ordinary text it must leave alone and
  on each other reading of an ambiguous input, including a construct that is never closed, not only
  on the cases it was written to catch.
- Every behaviour that DESIGN.md or a docstring states has a test that fails without it, and so does
  every rule written as a table: test the entries it must let through, not only those it refuses.
- In regexes, `$` accepts a trailing newline, so validate with `fullmatch`; `\b` treats `-` as a
  boundary, so put `(?<![\w-])` and `(?![\w-])` around names that can hold hyphens.
- When a second module needs a helper, move it to the module that owns its concept; don't import it
  from a sibling rule module or copy it.
