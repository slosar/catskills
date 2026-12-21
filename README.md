# catskills

A collection of [Claude Code](https://claude.com/claude-code) skills for scientific work, especially in astronomy/physics: reading, writing and submitting LaTeX papers, and running computations at NERSC.

## Skills

### [arxiv-read](arxiv-read/)
Reads arXiv papers from their original LaTeX source instead of scraping the HTML/PDF rendering. Downloads and unpacks the `/e-print/` source for a given arXiv link or ID, so equations, tables, macros, and the bibliography can be read exactly as the authors wrote them rather than through a lossy PDF/HTML conversion. It follows arXiv's [policy for automated access](https://info.arxiv.org/help/robots.html): it fetches from `export.arxiv.org` (the host arXiv sets aside for scripts), spaces requests at least one second apart even across parallel runs, and backs off on HTTP 429/503.

### [arxiv-package](arxiv-package/)
Packages a LaTeX paper for arXiv submission. Pulls the latest source (e.g. from an Overleaf git remote), builds it, and collects exactly the files the build uses into a `.tar.gz` in `/tmp`, including the `.bbl` but not the `.bib`. It then checks the tarball with a clean `pdflatex`-only compile, as arXiv does, and prints the title, authors and abstract ready to paste into the submission form. It never submits anything itself.

### [adstex-references](adstex-references/)
Fills in bibliography/citations in a LaTeX document using [`adstex`](https://github.com/yymao/adstex). Given citation keys (arXiv IDs or ADS bibcodes) already placed in `\cite`-family commands, it looks each one up on NASA ADS and generates a correct, complete `.bib` file — avoiding hallucinated bibtex entries.

### [agentic-latex](agentic-latex/)
Enables agentic editing of LaTeX papers via placeholder macros that Claude fills in on request: `\acite` (add a citation, via adstex-references), `\afill` (fill in a small placeholder value/number backed by real evidence), `\awrite` (write a new section/paragraph), `\atable` (generate a table), `\afigure` (generate a figure) and `\adiag` (generate a diagram), with reproducibility instructions for tables and figures. It can also review the plan of a skeleton paper made of these macros before any of them are filled in.

### [nersc](nersc/)
Runs commands on, and transfers files to and from, NERSC (Perlmutter) over an SSH master connection that the user opens and authenticates. Covers batch job etiquette, where to store files, and where to find commonly used public cosmological data. It expects the SSH host aliases `nersc` and `nersc-ctrl` to be configured, and `$ALLOC` and `$PROJ_DIR` to be set on NERSC.

## License

MIT
