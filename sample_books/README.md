# sample_books — built-in demo corpora

Every file in this directory is **original teaching text** written for this project. No third-party
source is reproduced and no copyrighted textbook is redistributed here. Each document carries its
provenance as its first blockquote, so the statement travels with the file if it is copied out of
this directory.

The app accepts PDF and Markdown uploads; these samples ship as Markdown only, so they stay small,
diff-able and reviewable as text. Upload your own PDF if you want to exercise the PDF parser and
page index.

| File | Input | Words | Sections | Characters | Token estimate | SHA-256 (first 12) |
|---|---|---|---|---|---|---|
| `distributed-microgrids.md` | `.md` | 3,155 | 10 | 17,135 | 4,284 | `a3c3b63dff42` |
| `orbital-reentry.md` | `.md` | 3,130 | 10 | 16,415 | 4,104 | `4d164cb6ebe3` |
| `compressible-flow-primer.md` | `.md` | 2,747 | 12 | 14,537 | 3,635 | `1ab2d2dd9249` |
| `dummy-oscillator.md` | `.md` | 245 | 5 | 1,079 | 270 | `fc02e56d048b` |

Measured on 2026-12-14 by parsing each file with the app's own ingester
(`app/ingest.py: parse_document`). `sections` is the count of heading-derived sections — the
Markdown ingester synthesises one "page" per heading block, and that page count is what the
section index reports. `Token estimate` is the documented local heuristic
(`ceil(characters / 4)`), **not** a tokenizer count.

## What each corpus is for

- **`distributed-microgrids.md`** — per-unit quantities defined in Section 1 and reused throughout;
  a droop-control relationship plus a stability table, so a lab can combine a control law from one
  section with a constant from another.
- **`orbital-reentry.md`** — atmospheric density model, ballistic coefficient and heating relation;
  Earth constants live in a table in Section 1, far from the equations that use them.
- **`compressible-flow-primer.md`** — the deepest corpus: isentropic relations, the choking
  criterion, normal and oblique shocks, Prandtl–Meyer fans and a worked cold-gas nozzle. Values
  defined early are reused late on purpose (the `0.040415` choked mass-flow constant of Section 3
  is reused in Sections 7.1 and 7.2), which is exactly the cross-section dependency a chunked
  retrieval pipeline cannot resolve.
- **`dummy-oscillator.md`** — a tiny spring-mass document used as a fast smoke test for ingestion
  and lab rendering.

Each has numbered top-level sections, ASCII equations, at least one table of constants, and at
least one value that is only defined by an earlier section.

## Licence

These documents are original works created for this project and are distributed with it under the
same terms as the rest of the repository. See `../CREDITS.md`.
