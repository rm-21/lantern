# Guardrails

Rules learned from reviews: each one stands for a mistake that was made more than once. Keep the list
short; sharpen a rule rather than adding a second one.

- Every heuristic (a lexer, a pattern, a detector) gets tests on ordinary text it must leave alone and
  on each other reading of an ambiguous input, including a construct that is never closed, not only
  on the cases it was written to catch.
- Every behaviour that DESIGN.md or a docstring states has a test that fails without it, and so does
  each branch of it (the empty, one and many cases, with and without each optional part, and each
  `except` and `finally` clause), each clause of a compound condition on its own, each state of a flag, each entry
  point that shares a rule, and every rule written as a table: test every entry (a test walks the table
  itself, so a new entry can't go untested), and the near names it must let through. A test table keeps
  each case's name beside it (`pytest.param(..., id=...)`), never in a second list. A feature with a main path and a fallback is tested along both: stub what the test
  browser or machine lacks (a platform API, the clock, a time zone) rather than testing only the path
  it happens to take; a table of ranges is tested at each boundary. A layout rule is measured in the
  browser on every shape of content the code can render there (empty, each kind of first element,
  opened and closed), not only on the one it was written for. A test that something did not happen sends an input that would otherwise have made
  it happen. Prove each new test by breaking the code it covers (delete the branch, empty the table) and
  watching it fail; a test that also passes by another path proves nothing.
- In regexes, `$` accepts a trailing newline, so validate with `fullmatch`; `\b` treats `-` as a
  boundary, so put `(?<![\w-])` and `(?![\w-])` around names that can hold hyphens.
- When a second module needs a helper, move it to the module that owns its concept; don't import it
  from a sibling rule module or copy it. Tests too: a setup or helper a second test file needs moves
  to `tests/helpers.py`, and the first file uses it from there. A name, path, title, URL or quoted
  phrase used in more than one place (code, templates or config, even within one module, and inside a
  message, a regex or a template string) comes from one constant or function, and every caller moves
  onto it; a value that must be copied where it can't be imported (an SVG, a template, a range or size both a stylesheet and a script need) gets a test
  comparing the copy to its source. When one member of a family has a constant, give its siblings
  theirs too. A closed set of kinds is declared once (a type's fields or one table); every other list,
  order or lookup of it is derived from that declaration, never typed out again (a list in a doc is filled in from it or tested against it); a lookup by kind
  matches subclasses (`isinstance`), and a test walks every member against the table.
- Code reading data that passed a validator assumes only what the validator checks: read its rules
  before relying on uniqueness, reserved names or a normal form.
- Reading a file, a network answer or text that a person or another machine wrote catches everything
  the read and the parse can raise (OS errors, bad encoding, a client library's own errors beyond its
  documented base class, and errors raised while reading an error answer's body) and every shape the
  data can take (a list where an object was expected), and says which file or service to fix; never a
  traceback. A value that parses is not yet a valid one: check every property its consumers rely on (a
  URL's scheme, host and port and the parts it must not have, a number's range and type, a name's length
  and characters in every system it is copied into), with the parse call itself inside the same guard. Every handler around reads of the same data catches one named tuple of
  exceptions, so widening it for one widens it for all. A value from a request is checked for type, valid Unicode and size before
  any conversion that can fail on it. When a function's errors change, recheck every caller,
  including those that pass it text they built themselves.
- A doc that lists a command's cases (what it does, skips, refuses or falls back to), or a folder's files,
  in DESIGN.md, README.md and the `Raises` section of every caller's docstring, is updated from the code's branches (or the folder) whenever a branch
  or file is added, and so is a doc that summarises a check or states a guarantee ("every", "only",
  "never"): it names exactly what the code covers, allowlist and exceptions included: grep for the list, don't rely on memory. The same goes for every example of the
  command (it shows each option that became required) and for DESIGN.md's status line and build steps.
- A background loop (a poller, a worker thread) survives anything one pass can raise: guard the whole
  pass, every stage alike, logging a traceback for the unexpected, and keep every value it carries
  from pass to pass bounded (cap a retry counter, not only the wait computed from it).
- Work that must follow an operation whatever happens (cleanup, making a cache due, clearing a status
  flag) goes in a `finally` or on every exit path, so a failure in any step still does it.
- After a rename, split or merge, search code, tests, comments and docs for the old name, the words it
  implied, and every comment or summary that pointed at the old shape, and update them in the same
  change: that includes the old name inside other names (CSS classes and custom properties, element
  ids, local variables, test names and fixtures), searched as a substring, not as a word.
- A restyle of a third-party component is tested over every variant the library has, enumerated from
  the library rather than from the ones in hand: each kind it draws, its hover and focus states, and
  its pseudo-elements.
- Anything that animates is tested both ways (entering and leaving a state, and that the initial state
  doesn't animate) at every breakpoint whose rules differ, measured frame by frame.
- Every example and instruction in a user-facing doc is checked by running it: a test feeds each
  example to the tool's own loader or checker, placed where the doc says it lives (a nested folder, not
  only the top), and step-by-step instructions are followed once from an empty start, along each path
  they offer, before they ship.
