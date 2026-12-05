# Guardrails

Rules learned from reviews: each one stands for a mistake that was made more than once. Keep the list
short; sharpen a rule rather than adding a second one.

- Every heuristic (a lexer, a pattern, a detector) gets tests on ordinary text it must leave alone and
  on each other reading of an ambiguous input, including a construct that is never closed, not only
  on the cases it was written to catch.
- Every behaviour that DESIGN.md or a docstring states has a test that fails without it, and so does
  each branch of it (the empty, one and many cases, with and without each optional part, and each
  `except` clause) and every rule written as a table: test every entry, and the near names it must let
  through. Prove each new test by breaking the code it covers (delete the branch, empty the table) and
  watching it fail; a test that also passes by another path proves nothing.
- In regexes, `$` accepts a trailing newline, so validate with `fullmatch`; `\b` treats `-` as a
  boundary, so put `(?<![\w-])` and `(?![\w-])` around names that can hold hyphens.
- When a second module needs a helper, move it to the module that owns its concept; don't import it
  from a sibling rule module or copy it. Tests too: a setup or helper a second test file needs moves
  to `tests/helpers.py`, and the first file uses it from there. A name, path, title or URL used in more than one place (code,
  templates or config, even within one module) comes from one constant or function, and every caller
  moves onto it; when one member of a family has a constant, give its siblings theirs too. A closed
  set of kinds is declared once (a type's fields or one table); every other list, order or lookup of
  it is derived from that declaration, never typed out again.
- Code reading data that passed a validator assumes only what the validator checks: read its rules
  before relying on uniqueness, reserved names or a normal form.
- Reading a file or parsing text that a person or another machine wrote catches everything the read
  and the parse can raise (OS errors, bad encoding, and a library's errors beyond its documented base
  class) and says which file to fix; never a traceback. When a function's errors change, recheck
  every caller, including those that pass it text they built themselves.
- A doc that lists a command's cases (what it does, skips or refuses) is updated from the code's
  branches whenever a branch is added: grep the docs for the list, don't rely on memory.
- A background loop (a poller, a worker thread) survives anything one pass can raise: guard the whole
  pass, every stage alike, logging a traceback for the unexpected, and keep every value it carries
  from pass to pass bounded (cap a retry counter, not only the wait computed from it).
