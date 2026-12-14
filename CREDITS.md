# Credits

## Built by

The Textbook-to-Playable-Lab project was built by a small team of AI coding agents working under a
human owner, who set the requirements, approved scope and reviewed every milestone. The team
collectively owns the architecture and API contract, the `app/` service and its offline test
suite, the `frontend/` studio UI, and the original sample corpora.

Built for the SubQ Contextmaxing competition (`#BuiltWithSavant`).

## Third-party software

| Component | Licence | Notes |
|---|---|---|
| [FastAPI](https://fastapi.tiangolo.com/) | MIT | HTTP service |
| [Uvicorn](https://www.uvicorn.org/) | BSD-3-Clause | ASGI server |
| [PyMuPDF](https://pymupdf.readthedocs.io/) | **AGPL-3.0** | PDF text extraction and page index |
| [python-multipart](https://github.com/Kludex/python-multipart) | Apache-2.0 | multipart uploads |
| [pytest](https://pytest.org/) | MIT | test runner (dev) |
| [HTTPX](https://www.python-httpx.org/) | BSD-3-Clause | provider client + test transport |
| [SubQ Savant](https://subq.ai/) | provider terms | model API (`subq-savant-1.4`) |

`requirements.txt` is a hash-locked lockfile; every pin and hash was resolved against official PyPI
artifacts. **PyMuPDF is AGPL-3.0** — it is fine for this source-available entry, but review that
obligation before shipping a closed or hosted derivative.

The numeric self-check runs in Node's built-in `vm` module. No npm dependency is installed and no
JavaScript package is vendored.

## Fonts, images and assets

No web font, icon set, stock image or CDN asset is used. The UI is system fonts and CSS; canvas
graphics are drawn at runtime. The colour palette and component styles are original.

## Sample corpora

All sample documents bundled in `sample_books/` are original teaching text written for this
project — see `sample_books/README.md` for per-file provenance and the measured corpus inventory.
No copyrighted textbook is redistributed with this repository.

A 220-page subset of OpenStax *University Physics Volume 1* (CC BY 4.0, © OpenStax, Rice
University) was used locally during development to exercise whole-document context. It is **not**
included here. You can fetch the full book from <https://openstax.org/details/books/university-physics-volume-1>
under the terms of its CC BY 4.0 licence; reduce it to a ~220-page excerpt yourself if you want to
repeat the measurement quoted in the README.
