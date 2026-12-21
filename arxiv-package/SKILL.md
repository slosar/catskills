---
name: arxiv-package
description: Package a LaTeX paper's source for arXiv submission — pull the latest source (e.g. from an Overleaf git remote), find the main .tex, build with pdflatex+bibtex to convergence, collect exactly the .tex/figure/.bbl/local-style files the build uses (never the .bib), tar.gz them into /tmp, verify the tarball with a clean pdflatex-only compile (as arXiv does, no bibtex), and print title, author list and abstract ready to paste into the arXiv submission form. Use this whenever the user wants to submit, upload, prepare, package or "make a tarball" of a paper for arXiv, asks for an arXiv-ready source bundle, or wants the abstract/author list formatted for the arXiv form — even if they don't say "package".
---

# arxiv-package

Turns a LaTeX project directory into an arXiv-ready `.tar.gz` in `/tmp`, with a
clean-compile gate and copy-paste metadata. The deterministic work lives in
`scripts/arxiv_package.py` (Python 3 stdlib only; needs `pdflatex`, `bibtex`
or `biber`, `tar`, and `git` if the project is a repo).

## Workflow

Run the script from the paper's directory (or pass `--dir`):

```bash
python3 <skill-dir>/scripts/arxiv_package.py [--dir PATH] [--main FILE.tex] [--no-pull] [--out /tmp/name.tar.gz]
```

It performs, in order, and prints a header for each stage:

1. **git pull** from the default remote if inside a git repo (Overleaf git
   projects included). Uncommitted local changes are reported, not touched.
2. **Main document**: the unique `.tex` whose uncommented source contains
   `\begin{document}`.
3. **Build**: `pdflatex -recorder` plus `bibtex` (or `biber` if biblatex
   produced a `.bcf`) until the `.aux` is stable and the log has no rerun
   requests. bibtex reruns only when the citation set changes.
4. **File collection** from the `.fls` recorder file, i.e. exactly what TeX
   opened: every `\input`/`\include`d `.tex` (recursively, however included),
   every figure (whatever command or `\graphicspath` loaded it), local
   `.sty/.cls`-type files, and the `.bbl` (plus `.ind`/`.gls` if present).
   The `.bst` named by `\bibliographystyle` is read by bibtex, not TeX, so it
   is not in the `.fls`; it is taken from the `\bibstyle` line of the `.aux`
   and shipped when it lives in the project (arXiv complains if a
   non-standard style is missing, even though it uses the `.bbl`).
   `.bib`, `.aux`, logs and other generated files are excluded. A regex scan
   of the source is used only as a cross-check and lists things referenced but
   not actually read (usually `\iffalse`d or unused material — these are
   intentionally left out).
5. **Tarball**: `tar zcvf /tmp/<project>-arxiv-<timestamp>.tar.gz` with paths
   relative to the main file's directory (macOS `._` files suppressed).
6. **Gate**: extract into a fresh `/tmp/arxiv-test-*` directory and run
   `pdflatex` only — no bibtex, since arXiv doesn't run it — until
   convergence. PASS requires: zero exit status, convergence, no undefined
   citations/references, no missing `.bbl`, and the same page count as the
   source build. On failure the test directory is kept for inspection.
7. **Metadata**: title, authors and abstract, cleaned for the arXiv form.

## Handling outcomes (exit codes)

- **2 – main file ambiguous or missing.** The script prints
  `MAIN_FILE_AMBIGUOUS` and the candidates (e.g. `paper.tex` and
  `response_to_referee.tex`). Ask the user which one is the paper, then rerun
  with `--main`. Don't guess — shipping the wrong document is worse than a
  question.
- **3 – git pull failed.** Show the git error (merge conflict, auth, no
  upstream). Don't resolve conflicts or force anything; let the user decide,
  or rerun with `--no-pull` if they say so.
- **4 – build failed.** Show the TeX error excerpt the script prints and
  diagnose it from the source.
- **5 – gate failed.** Do not hand over the tarball as ready. Explain the
  cause from the printed problems and the kept test directory's `.log`.
  Typical causes: a citation missing from the `.bib` (bibtex warns "didn't find
  a database entry"), a figure loaded from outside the tree, a file-name case
  mismatch that a case-insensitive filesystem hid. Fix causes in the source
  (with the user's agreement), never by editing the tarball, then rerun the
  whole script.
- **6 – packaging problem**, most often the build reads files from outside the
  project directory (`../figures/x.pdf`, a personal `~/texmf` style). arXiv
  needs a self-contained tree; report the paths.

Relay every `WARNING:` line. The most important ones:

- `\pdfoutput=1` missing from the first five lines of the main file.
- biblatex/biber: arXiv only uses the shipped `.bbl` if the local biblatex
  version matches arXiv's TeX Live; say so explicitly.
- tarball over 50 MB, or file names with spaces/unusual characters.

A PASS on the local TeX Live is strong evidence, not proof: arXiv's TeX Live
year may differ from the local one.

## Presenting the metadata

The extraction is heuristic (journal classes differ: revtex/aastex use one
`\author` per person, MNRAS/A&A pack everyone into one `\author` with `\and`
and superscripts, collaboration papers keep authors in separate files). Before
presenting, read the `\title`, `\author` and abstract in the source and
correct the script's output where it is wrong or incomplete — missing authors,
affiliation fragments that leaked in, macros left unexpanded (the script
expands only zero-argument `\newcommand`s and warns about the rest).

Present the final result as three separate fenced code blocks (title,
authors, abstract) so each can be copied with one click. Conventions for the
arXiv form:

- Authors: comma-separated full names, no affiliations, no footnote markers.
  Accents are converted to Unicode (`An\v{z}e` → `Anže`).
- Abstract: plain text; inline TeX math in `$...$` is fine and kept verbatim;
  citations, `\ref`s and footnotes are removed (and reported); font commands
  are dropped; `~` becomes a space. Paragraph breaks are emitted as a newline
  followed by two spaces, which arXiv renders as a new paragraph. arXiv's
  limit is 1920 characters; the script warns if it's exceeded.

Finish with the tarball path and the gate result. Don't commit, push, or
submit anything.

## Other flags

- `--metadata-only`: skip everything except stage 7 (useful when only the
  form text is needed).
- `--keep-test-dir`: keep the clean-compile directory even on PASS.
- `--max-passes N`: cap on pdflatex passes per build (default 6).
