#!/usr/bin/env python3
"""Package a LaTeX paper for arXiv submission.

Stages:
  1. git pull (default remote) if inside a git repo
  2. find the main .tex file (the one containing \\begin{document})
  3. pdflatex + bibtex/biber until convergence (with -recorder)
  4. collect every project file actually read (from the .fls): .tex, images,
     local .sty/.cls, the .bbl and a local .bst (arXiv expects the style
     named by \\bibliographystyle to be present) -- never the .bib
  5. tar zcvf into /tmp
  6. extract into a clean dir, run pdflatex only (no bibtex) until
     convergence -- this is the gate
  7. print title / authors / abstract for the arXiv submission form

Exit codes: 0 ok, 2 main file ambiguous/missing, 3 git pull failed,
            4 build failed, 5 clean-compile gate failed, 6 packaging problem.
Stdlib only.
"""

import argparse
import datetime as _dt
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata

MAX_PASSES_DEFAULT = 6
LATEX_TIMEOUT = 600

# Files pdflatex reads back but that it (or a tool) generated. Anything that
# pdflatex both reads and writes is dropped automatically; these are the
# tool-generated inputs arXiv cannot regenerate and therefore must ship.
PREBUILT_KEEP = (".bbl", ".ind", ".gls", ".nls", ".acr")
NEVER_SHIP = (".bib", ".blg", ".log", ".aux", ".fls", ".fdb_latexmk",
              ".synctex.gz", ".bcf", ".run.xml", ".out", ".toc", ".lof",
              ".lot", ".nav", ".snm", ".vrb", ".xdv")

RERUN_RE = re.compile(
    r"(Rerun to get|Please rerun LaTeX|Rerun LaTeX|may have changed\. Rerun|"
    r"Label\(s\) may have changed|Please \(re\)run|Citation\(s\) may have changed|"
    r"Rerun to get outlines)", re.I)
UNDEF_RE = re.compile(
    r"(Citation [`'][^']*' (on page \d+ )?undefined|"
    r"Reference [`'][^']*' (on page \d+ )?undefined|"
    r"There were undefined (references|citations)|"
    r"Empty `thebibliography' environment|No file [^\s]+\.bbl)")


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def hdr(msg):
    print("\n" + "=" * 72 + f"\n== {msg}\n" + "=" * 72, flush=True)


def strip_comments(text):
    out = []
    for line in text.splitlines():
        # % not preceded by an odd number of backslashes
        m = re.search(r"(?<!\\)(?:\\\\)*%", line)
        out.append(line[: m.start() + (len(m.group(0)) - 1)] if m else line)
    return "\n".join(out)


def read(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def file_hash(path):
    if not os.path.exists(path):
        return None
    with open(path, "rb") as f:
        return hashlib.sha1(f.read()).hexdigest()


def brace_arg(s, i):
    """s[i] must be '{'. Return (content, index_after_closing_brace)."""
    assert s[i] == "{"
    depth, j = 0, i
    while j < len(s):
        c = s[j]
        if c == "\\":
            j += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return s[i + 1 : j], j + 1
        j += 1
    return s[i + 1 :], len(s)


def skip_ws(s, i):
    while i < len(s) and s[i] in " \t\n":
        i += 1
    return i


def find_command_args(text, name, nargs=1, optional=True):
    """Yield lists of brace arguments for each \\name[opt]{a}{b}..."""
    for m in re.finditer(r"\\" + name + r"(?![A-Za-z@])", text):
        i = skip_ws(text, m.end())
        if optional and i < len(text) and text[i] == "[":
            depth = 0
            while i < len(text):
                if text[i] == "[":
                    depth += 1
                elif text[i] == "]":
                    depth -= 1
                    if depth == 0:
                        i += 1
                        break
                i += 1
            i = skip_ws(text, i)
        args = []
        for _ in range(nargs):
            i = skip_ws(text, i)
            if i < len(text) and text[i] == "{":
                a, i = brace_arg(text, i)
                args.append(a)
            else:
                break
        if args:
            yield args


def remove_command(text, name, nargs=1):
    """Delete \\name[opt]{...}... entirely."""
    while True:
        m = re.search(r"\\" + name + r"(?![A-Za-z@])\*?", text)
        if not m:
            return text
        i = skip_ws(text, m.end())
        if i < len(text) and text[i] == "[":
            k = text.find("]", i)
            i = skip_ws(text, k + 1) if k >= 0 else i
        for _ in range(nargs):
            i = skip_ws(text, i)
            if i < len(text) and text[i] == "{":
                _, i = brace_arg(text, i)
        text = text[: m.start()] + text[i:]


def unwrap_command(text, name):
    """Replace \\name{X} by X."""
    while True:
        m = re.search(r"\\" + name + r"(?![A-Za-z@])\s*\{", text)
        if not m:
            return text
        a, j = brace_arg(text, m.end() - 1)
        text = text[: m.start()] + a + text[j:]


# --------------------------------------------------------------------------
# accents -> unicode
# --------------------------------------------------------------------------

_SYM_ACC = {"'": "\u0301", "`": "\u0300", "^": "\u0302", '"': "\u0308",
            "~": "\u0303", "=": "\u0304", ".": "\u0307"}
_LET_ACC = {"u": "\u0306", "v": "\u030C", "H": "\u030B", "c": "\u0327",
            "k": "\u0328", "r": "\u030A", "d": "\u0323", "b": "\u0331"}
_SPECIAL = {"ss": "ß", "o": "ø", "O": "Ø", "l": "ł", "L": "Ł", "aa": "å",
            "AA": "Å", "ae": "æ", "AE": "Æ", "oe": "œ", "OE": "Œ", "i": "ı",
            "j": "ȷ"}


def accents_to_unicode(s):
    L = r"(\\[ij](?![A-Za-z])|[A-Za-z])"
    base = lambda ch: {"\\i": "i", "\\j": "j"}.get(ch, ch)
    comb = lambda ch, acc: unicodedata.normalize("NFC", base(ch) + acc)
    sym = r"\\([\'`^\"~=.])\s*(?:\{\s*" + L + r"\s*\}|" + L + r")"
    let = r"\\([uvHckrdb])(?:\s*\{\s*" + L + r"\s*\}|\s+" + L + r")"
    spc = r"\\(ss|aa|AA|ae|AE|oe|OE|o|O|l|L)(?![A-Za-z])(?:\{\}|[ \t]+)?"
    f_sym = lambda m: comb(m.group(2) or m.group(3), _SYM_ACC[m.group(1)])
    f_let = lambda m: comb(m.group(2) or m.group(3), _LET_ACC[m.group(1)])
    f_spc = lambda m: _SPECIAL[m.group(1)]
    for pat, f in ((sym, f_sym), (let, f_let), (spc, f_spc)):
        s = re.sub(r"\{" + pat + r"\s*\}", f, s)   # {\'e}  form
        s = re.sub(pat, f, s)                      # \'e, \'{e}, \v c
    # \l, \o etc. eat the following space in TeX: "Ma\l gorzata"
    return s


# --------------------------------------------------------------------------
# stage 1: git
# --------------------------------------------------------------------------

def git_pull(path):
    r = subprocess.run(["git", "-C", path, "rev-parse", "--show-toplevel"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print("Not a git repository -- skipping pull.")
        return True
    top = r.stdout.strip()
    print(f"Git repo at {top}; running `git pull` (default remote).")
    r = subprocess.run(["git", "-C", top, "pull"], capture_output=True, text=True)
    print(r.stdout.strip())
    if r.returncode != 0:
        print(r.stderr.strip(), file=sys.stderr)
        print("git pull FAILED.", file=sys.stderr)
        return False
    st = subprocess.run(["git", "-C", top, "status", "--porcelain"],
                        capture_output=True, text=True).stdout.strip()
    if st:
        print("Note: working tree has uncommitted changes:\n" + st)
    return True


# --------------------------------------------------------------------------
# stage 2: main file
# --------------------------------------------------------------------------

def find_main_candidates(root):
    cands = []
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if not d.startswith(".")]
        for fn in fns:
            if fn.endswith(".tex"):
                p = os.path.join(dp, fn)
                if re.search(r"\\begin\s*\{document\}", strip_comments(read(p))):
                    cands.append(os.path.relpath(p, root))
    return sorted(cands)


# --------------------------------------------------------------------------
# stage 3: build
# --------------------------------------------------------------------------

def run_pdflatex(cwd, stem, recorder=True):
    cmd = ["pdflatex", "-interaction=nonstopmode", "-file-line-error",
           "-halt-on-error"]
    if recorder:
        cmd.append("-recorder")
    cmd.append(stem + ".tex")
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                       errors="replace", timeout=LATEX_TIMEOUT)
    log = read(os.path.join(cwd, stem + ".log")) if os.path.exists(
        os.path.join(cwd, stem + ".log")) else r.stdout
    return r.returncode, log


def aux_bib_signature(cwd, stem):
    """Citation-relevant content of the main aux and any \\@input'ed auxes."""
    sig, todo, seen = [], [stem + ".aux"], set()
    while todo:
        a = todo.pop()
        if a in seen:
            continue
        seen.add(a)
        p = os.path.join(cwd, a)
        if not os.path.exists(p):
            continue
        for line in read(p).splitlines():
            if line.startswith(("\\citation", "\\bibdata", "\\bibstyle", "\\abx@aux")):
                sig.append(line)
            m = re.match(r"\\@input\{(.+?)\}", line)
            if m:
                todo.append(m.group(1))
    return hashlib.sha1("\n".join(sig).encode()).hexdigest(), sig


def uses_biber(cwd, stem):
    return os.path.exists(os.path.join(cwd, stem + ".bcf"))


def run_bib(cwd, stem):
    if uses_biber(cwd, stem):
        print("  biblatex detected -> running biber")
        r = subprocess.run(["biber", stem], cwd=cwd, capture_output=True, text=True)
    else:
        print("  running bibtex")
        r = subprocess.run(["bibtex", stem], cwd=cwd, capture_output=True, text=True)
    out = r.stdout + r.stderr
    warns = [l for l in out.splitlines() if re.search(r"Warning|ERROR|error message", l)]
    for w in warns[:30]:
        print("    " + w)
    return r.returncode, out


def converged(log, aux_before, aux_after):
    return aux_before == aux_after and not RERUN_RE.search(log)


def build(cwd, stem, max_passes):
    """pdflatex/bibtex loop. Returns (ok, final_log)."""
    last_bib_sig = None
    aux_prev = file_hash(os.path.join(cwd, stem + ".aux"))
    for n in range(1, max_passes + 1):
        print(f"  pdflatex pass {n}")
        rc, log = run_pdflatex(cwd, stem)
        if rc != 0:
            print_errors(log)
            return False, log
        sig, lines = aux_bib_signature(cwd, stem)
        has_bib = any(l.startswith(("\\bibdata", "\\abx@aux")) for l in lines) \
            or uses_biber(cwd, stem)
        if has_bib and sig != last_bib_sig:
            brc, _ = run_bib(cwd, stem)
            if brc != 0:
                print("  bibliography tool returned non-zero exit status "
                      "(see warnings above); continuing, the gate will catch "
                      "missing citations.")
            last_bib_sig = sig
            aux_prev = None  # force another latex pass
            continue
        aux_now = file_hash(os.path.join(cwd, stem + ".aux"))
        if n > 1 and converged(log, aux_prev, aux_now):
            print(f"  converged after {n} pdflatex passes")
            return True, log
        aux_prev = aux_now
    print(f"  did NOT converge in {max_passes} passes")
    return False, log


def print_errors(log):
    lines = log.splitlines()
    for i, l in enumerate(lines):
        if l.startswith("!") or re.match(r"^[^:\s]+\.tex:\d+:", l):
            print("\n".join("    " + x for x in lines[i : i + 6]))
            break


def report_warnings(log, label):
    probs = sorted(set(m.group(0) for m in UNDEF_RE.finditer(log)))
    if probs:
        print(f"  [{label}] problems in log:")
        for p in probs[:40]:
            print("    " + p)
    return probs


def pages_in_log(log):
    m = re.search(r"Output written on \S+ \((\d+) pages?", log)
    return int(m.group(1)) if m else None


# --------------------------------------------------------------------------
# stage 4: collect files
# --------------------------------------------------------------------------

def collect_files(cwd, stem):
    fls = os.path.join(cwd, stem + ".fls")
    if not os.path.exists(fls):
        raise SystemExit("No .fls recorder file produced -- cannot determine inputs.")
    pwd, inputs, outputs = cwd, [], set()
    for line in read(fls).splitlines():
        if line.startswith("PWD "):
            pwd = line[4:]
        elif line.startswith("INPUT "):
            inputs.append(line[6:])
        elif line.startswith("OUTPUT "):
            outputs.add(os.path.realpath(os.path.join(pwd, line[7:])))
    root = os.path.realpath(cwd)
    keep, outside, dropped = [], [], []
    seen = set()
    for f in inputs:
        p = os.path.realpath(os.path.join(pwd, f))
        if p in seen:
            continue
        seen.add(p)
        if not p.startswith(root + os.sep):
            system = (p.startswith(("/usr/", "/opt/", "/etc/", "/var/", "/Library/",
                                    "/Applications/", "/nix/", "/System/"))
                      or re.search(r"/(texmf[^/]*|\.?texlive[^/]*|MiKTeX|fonts)/", p)
                      or re.search(r"\.(map|enc|pfb|tfm|vf|fmt|cnf|otf|ttf)$", p))
            if not system:
                outside.append(p)  # e.g. ../figs/x.pdf or ~/mystyles/foo.sty
            continue
        rel = os.path.relpath(p, root)
        low = rel.lower()
        if low.endswith(NEVER_SHIP) and not low.endswith(PREBUILT_KEEP):
            dropped.append(rel)
            continue
        if p in outputs and not low.endswith(PREBUILT_KEEP):
            dropped.append(rel)  # generated by pdflatex itself
            continue
        if os.path.basename(rel).startswith("."):
            continue
        keep.append(rel)
    return sorted(keep), outside, dropped


def local_bst(cwd, stem):
    """The .bst files named by \\bibstyle in the .aux that live in the project.

    bibtex reads them, not pdflatex, so they are not in the .fls. arXiv does
    not run bibtex when a .bbl is shipped, but it checks for the style file
    named by \\bibliographystyle and complains if a non-standard one is absent.
    """
    root = os.path.realpath(cwd)
    found = []
    aux = os.path.join(cwd, stem + ".aux")
    if not os.path.exists(aux):
        return found
    for m in re.finditer(r"\\bibstyle\{([^}]*)\}", read(aux)):
        for name in m.group(1).split(","):
            name = name.strip()
            if not name:
                continue
            rel = name if name.endswith(".bst") else name + ".bst"
            p = os.path.realpath(os.path.join(cwd, rel))
            if p.startswith(root + os.sep) and os.path.isfile(p):
                found.append(os.path.relpath(p, root))
    return found


def categorize(files):
    cats = {"tex": [], "images": [], "bbl/prebuilt": [], "style/class": [], "other": []}
    for f in files:
        e = os.path.splitext(f)[1].lower()
        if e == ".tex":
            cats["tex"].append(f)
        elif e in (".pdf", ".png", ".jpg", ".jpeg", ".eps", ".ps", ".gif",
                   ".tif", ".tiff", ".svg", ".pgf", ".tikz", ".mps"):
            cats["images"].append(f)
        elif e in PREBUILT_KEEP:
            cats["bbl/prebuilt"].append(f)
        elif e in (".sty", ".cls", ".clo", ".cfg", ".def", ".bst"):
            cats["style/class"].append(f)
        else:
            cats["other"].append(f)
    return cats


def static_scan(root, main_rel):
    """Regex scan of \\input/\\include/\\includegraphics, as a cross-check."""
    found_tex, found_img, todo, seen = set(), set(), [main_rel], set()
    gpaths = [""]
    while todo:
        rel = todo.pop()
        if rel in seen:
            continue
        seen.add(rel)
        p = os.path.join(root, rel)
        if not os.path.exists(p):
            if os.path.exists(p + ".tex"):
                rel, p = rel + ".tex", p + ".tex"
            else:
                continue
        found_tex.add(os.path.normpath(rel))
        t = strip_comments(read(p))
        for args in find_command_args(t, "graphicspath", 1, optional=False):
            gpaths += re.findall(r"\{([^{}]*)\}", args[0])
        for cmd in ("input", "include", "subfile", "InputIfFileExists"):
            for args in find_command_args(t, cmd, 1, optional=False):
                todo.append(args[0].strip())
        for m in re.finditer(r"\\input\s+([^\s{}\\]+)", t):
            todo.append(m.group(1))
        for cmd in ("includegraphics", "includepdf", "plotone", "epsscale"):
            for args in find_command_args(t, cmd, 1):
                found_img.add(args[0].strip())
    return found_tex, found_img, gpaths


# --------------------------------------------------------------------------
# stage 7: metadata
# --------------------------------------------------------------------------

def flatten(root, rel, depth=0):
    p = os.path.join(root, rel)
    if not os.path.exists(p) and os.path.exists(p + ".tex"):
        p = p + ".tex"
    if not os.path.exists(p) or depth > 20:
        return ""
    t = strip_comments(read(p))

    def repl(m):
        return flatten(root, m.group(2).strip(), depth + 1)

    return re.sub(r"\\(input|include|subfile)\s*\{([^}]*)\}", repl, t)


def simple_macros(text):
    """Zero-argument \\newcommand / \\def / \\renewcommand definitions."""
    macros = {}
    pat = re.compile(r"\\(?:re)?newcommand\*?\s*\{?\\([A-Za-z@]+)\}?\s*(\[\d\])?\s*\{"
                     r"|\\(?:DeclareRobustCommand|providecommand)\*?\s*\{?\\([A-Za-z@]+)\}?\s*(\[\d\])?\s*\{"
                     r"|\\def\\([A-Za-z@]+)\s*\{")
    for m in pat.finditer(text):
        name = m.group(1) or m.group(3) or m.group(5)
        nargs = m.group(2) or m.group(4)
        if nargs:
            continue
        body, _ = brace_arg(text, m.end() - 1)
        macros[name] = body
    return macros


def expand_macros(s, macros):
    for _ in range(6):
        new = s
        for k, v in macros.items():
            new = re.sub(r"\\" + re.escape(k) + r"(?![A-Za-z@])(\{\})?",
                         lambda m, v=v: v, new)
        if new == s:
            break
        s = new
    return s


def split_math(s):
    """Split into [(is_math, chunk)], math delimited by $...$, $$..$$, \\(..\\), \\[..\\]."""
    parts, i, buf = [], 0, ""
    pat = re.compile(r"(?<!\\)(\$\$|\$|\\\(|\\\[)")
    close = {"$$": "$$", "$": "$", "\\(": "\\)", "\\[": "\\]"}
    while True:
        m = pat.search(s, i)
        if not m:
            buf += s[i:]
            break
        buf += s[i : m.start()]
        d = m.group(1)
        e = s.find(close[d], m.end())
        while e > 0 and s[e - 1] == "\\" and d == "$":
            e = s.find("$", e + 1)
        if e < 0:
            buf += s[m.start() :]
            break
        parts.append((False, buf))
        buf = ""
        parts.append((True, "$" + s[m.end() : e] + "$"))
        i = e + len(close[d])
    parts.append((False, buf))
    return parts


def clean_text(s, warn):
    s = s.replace("\\xspace", "")
    s = re.sub(r"\\ensuremath\s*\{", lambda m: "\\ensuremath{", s)
    while "\\ensuremath{" in s:
        i = s.index("\\ensuremath{")
        a, j = brace_arg(s, i + len("\\ensuremath"))
        s = s[:i] + "$" + a + "$" + s[j:]
    out = []
    for is_math, chunk in split_math(s):
        if is_math:
            out.append(chunk)
            continue
        c = chunk
        for cmd in ("cite", "citep", "citet", "citealt", "citealp", "Cite",
                    "citeauthor", "citeyear", "ref", "eqref", "autoref",
                    "cref", "Cref", "label", "footnote"):
            if re.search(r"\\" + cmd + r"(?![A-Za-z])", c):
                warn.append(f"removed \\{cmd}{{...}} from abstract")
                c = remove_command(c, cmd)
        for cmd in ("emph", "textit", "textbf", "textrm", "textsc", "textsf",
                    "texttt", "text", "mbox", "mathrm", "textup", "textnormal",
                    "uline", "underline", "textsl", "hbox"):
            c = unwrap_command(c, cmd)
        c = re.sub(r"\\(sc|bf|it|rm|em|sl|tt|sf|scshape|bfseries|itshape)(?![A-Za-z])\s*", "", c)
        c = re.sub(r"\\url\s*\{([^}]*)\}", r"\1", c)
        c = re.sub(r"\\href\s*\{([^}]*)\}\s*\{([^}]*)\}", r"\2 (\1)", c)
        c = accents_to_unicode(c)
        c = (c.replace("``", '"').replace("''", '"').replace("~", " ")
             .replace("\\%", "%").replace("\\&", "&").replace("\\_", "_")
             .replace("\\#", "#").replace("\\,", " ").replace("\\ ", " ")
             .replace("\\@", "").replace("\\/", ""))
        c = re.sub(r"(?<!\\)[{}]", "", c)
        c = re.sub(r"[ \t]+([.,;:])", r"\1", c)
        out.append(c)
    s = "".join(out)
    return s


def normalize_ws(s):
    paras = [re.sub(r"\s+", " ", p).strip() for p in re.split(r"\n\s*\n", s)]
    return "\n  ".join(p for p in paras if p)


def extract_abstract(text, macros, warn):
    m = re.search(r"\\begin\s*\{abstract\}(.*?)\\end\s*\{abstract\}", text, re.S)
    if m:
        raw = m.group(1)
    else:
        args = next(find_command_args(text, "abstract", 5, optional=False), None)
        if not args:
            return None
        raw = "\n\n".join(args)  # A&A structured abstract: 4-5 arguments
    raw = remove_command(raw, "keywords")
    raw = expand_macros(raw, macros)
    s = normalize_ws(clean_text(raw, warn))
    left = sorted(set(re.findall(r"\\[A-Za-z]+",
                                 "".join(c for im, c in split_math(s) if not im))))
    if left:
        warn.append("unexpanded commands left in abstract text: " + " ".join(left))
    if len(s) > 1920:
        warn.append(f"abstract is {len(s)} chars; arXiv limit is 1920")
    return s


AFFIL_WORDS = re.compile(r"(Universit|Institut|Laborator|Department|Dept\.|"
                         r"College|School|Observatory|Center|Centre|Faculty|"
                         r"Street|Road|Avenue|Campus|@|\bUSA\b|\bUK\b|Italy|"
                         r"Slovenia|Germany|France|Japan|China|Spain)", re.I)


def extract_authors(text, macros, warn):
    names = []
    blocks = [a[0] for a in find_command_args(text, "author", 1)]
    if not blocks:
        return None
    for b in blocks:
        b = expand_macros(b, macros)
        for cmd, n in (("thanks", 1), ("footnote", 1), ("footnotemark", 0),
                       ("inst", 1), ("affil", 1), ("affiliation", 1),
                       ("altaffiliation", 1), ("email", 1), ("orcidlink", 1),
                       ("orcid", 1), ("corref", 1), ("fnref", 1),
                       ("IEEEauthorrefmark", 1), ("textsuperscript", 1),
                       ("IEEEmembership", 1), ("href", 1), ("fnmsep", 0),
                       ("footnotemark", 0), ("corauthref", 1)):
            b = remove_command(b, cmd, n)
        chunks = re.split(r"\\and(?![A-Za-z])|\\AND(?![A-Za-z])|\\And(?![A-Za-z])", b)
        for ch in chunks:
            lines = re.split(r"\\\\(?:\[[^\]]*\])?|\\newline", ch)
            for ln in lines:
                if re.match(r"\s*(\$\s*\^|\^)", ln) or AFFIL_WORDS.search(ln):
                    continue
                ln = re.sub(r"\$\s*\^\s*(\{[^}]*\}|\S)\s*\$", "", ln)
                ln = re.sub(r"\^\s*(\{[^}]*\}|\S)", "", ln)
                ln = re.sub(r"\$[^$]*\$", "", ln)
                ln = unwrap_command(ln, "textbf")
                ln = unwrap_command(ln, "textsc")
                ln = unwrap_command(ln, "large")
                ln = re.sub(r"\\(large|Large|small|bf|it|rm|sc|normalsize)(?![A-Za-z])", "", ln)
                ln = accents_to_unicode(ln).replace("~", " ")
                ln = re.sub(r"\\[,; ]", " ", ln)
                ln = re.sub(r"[{}*†‡§¶]", "", ln)
                for nm in re.split(r",|\band\b|;", ln):
                    nm = re.sub(r"\s+", " ", nm).strip(" .,") if not re.search(
                        r"\b[A-Z]\.$", nm.strip()) else re.sub(r"\s+", " ", nm).strip(" ,")
                    if nm and re.search(r"[A-Za-zÀ-ž]", nm) and not re.fullmatch(r"[\d\s,]+", nm):
                        names.append(nm)
    left = [n for n in names if "\\" in n]
    if left:
        warn.append("author names still contain TeX commands: " + "; ".join(left))
    return ", ".join(names)


def extract_title(text, macros):
    args = next(find_command_args(text, "title", 1), None)
    if not args:
        return None
    t = expand_macros(args[0], macros)
    t = remove_command(t, "thanks")
    t = remove_command(t, "footnote")
    t = re.sub(r"\\\\(\[[^\]]*\])?|\\newline", " ", t)
    return normalize_ws(clean_text(t, []))


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", default=".", help="project directory (default: cwd)")
    ap.add_argument("--main", help="main .tex file, relative to --dir")
    ap.add_argument("--no-pull", action="store_true", help="skip git pull")
    ap.add_argument("--out", help="output tarball path (default: /tmp/<proj>-arxiv-<stamp>.tar.gz)")
    ap.add_argument("--max-passes", type=int, default=MAX_PASSES_DEFAULT)
    ap.add_argument("--keep-test-dir", action="store_true")
    ap.add_argument("--metadata-only", action="store_true",
                    help="only print title/authors/abstract")
    a = ap.parse_args()
    root = os.path.realpath(a.dir)

    # 1 -- git
    if not a.no_pull and not a.metadata_only:
        hdr("1. git pull")
        if not git_pull(root):
            sys.exit(3)

    # 2 -- main file
    hdr("2. main document")
    if a.main:
        main_rel = a.main
        if not os.path.exists(os.path.join(root, main_rel)):
            print(f"{main_rel} not found in {root}")
            sys.exit(2)
    else:
        c = find_main_candidates(root)
        if len(c) != 1:
            print("MAIN_FILE_AMBIGUOUS" if c else "MAIN_FILE_NOT_FOUND")
            for x in c:
                print("  candidate: " + x)
            print("Re-run with --main <file>.")
            sys.exit(2)
        main_rel = c[0]
    print(f"main: {main_rel}")
    main_dir = os.path.dirname(os.path.join(root, main_rel))
    stem = os.path.splitext(os.path.basename(main_rel))[0]
    proj = os.path.basename(root.rstrip("/")) or stem

    main_src = read(os.path.join(main_dir, stem + ".tex"))
    warnings = []

    if a.metadata_only:
        print_metadata(main_dir, stem, warnings)
        return

    head = [l for l in main_src.splitlines() if l.strip()][:5]
    if not any(re.search(r"\\pdfoutput\s*=\s*1", l) for l in head):
        warnings.append("\\pdfoutput=1 is not within the first 5 lines of the main "
                        "file; arXiv recommends it so pdflatex is chosen reliably.")

    # 3 -- build
    hdr("3. pdflatex + bibtex until convergence")
    ok, log = build(main_dir, stem, a.max_passes)
    if not ok:
        print("BUILD FAILED")
        sys.exit(4)
    report_warnings(log, "source build")
    src_pages = pages_in_log(log)
    if uses_biber(main_dir, stem):
        warnings.append("biblatex/biber: arXiv uses the shipped .bbl only if its "
                        "biblatex version matches arXiv's TeX Live. Check the "
                        "biblatex version in the .bbl header against arXiv's.")

    # 4 -- files
    hdr("4. files to ship")
    files, outside, dropped = collect_files(main_dir, stem)
    if outside:
        print("ERROR: the build reads files outside the project directory; "
              "arXiv will not have them:")
        for o in outside:
            print("  " + o)
        sys.exit(6)
    if not any(f.endswith(".bbl") for f in files) and os.path.exists(
            os.path.join(main_dir, stem + ".bbl")):
        files.append(stem + ".bbl")
    for b in local_bst(main_dir, stem):
        if b not in files:
            files.append(b)
    for f in files:
        if "-eps-converted-to.pdf" in f:
            warnings.append(f"{f} is an epstopdf product; shipping it. Consider "
                            "converting EPS figures to PDF in the source.")
    if any(re.search(r"[^A-Za-z0-9_.+\-/]", f) for f in files):
        warnings.append("some file names contain characters arXiv dislikes "
                        "(spaces etc.): " + ", ".join(
                            f for f in files if re.search(r"[^A-Za-z0-9_.+\-/]", f)))
    for cat, fl in categorize(files).items():
        if fl:
            print(f"  {cat}:")
            for f in fl:
                print("    " + f)
    # cross-check with static scan
    st_tex, st_img, gpaths = static_scan(main_dir, stem + ".tex")
    ship_noext = {os.path.splitext(os.path.normpath(f))[0] for f in files}
    missing = []
    for t in st_tex:
        if os.path.splitext(t)[0] not in ship_noext and os.path.exists(os.path.join(main_dir, t)):
            missing.append(t)
    for im in st_img:
        cand = [os.path.splitext(os.path.normpath(os.path.join(g, im)))[0] for g in gpaths]
        if not any(c in ship_noext for c in cand):
            missing.append(im)
    if missing:
        print("  referenced in source but NOT read by the build "
              "(probably inside \\iffalse, a draft-mode switch, or unused):")
        for m in sorted(missing):
            print("    " + m)
    if dropped:
        print("  read by the build but deliberately not shipped: " + ", ".join(sorted(set(dropped))))

    # 5 -- tar
    hdr("5. tarball")
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    out = a.out or f"/tmp/{proj}-arxiv-{stamp}.tar.gz"
    env = dict(os.environ, COPYFILE_DISABLE="1")  # no macOS ._ files
    r = subprocess.run(["tar", "zcvf", out, "-C", main_dir] + files, env=env)
    if r.returncode != 0:
        print("tar failed")
        sys.exit(6)
    size = os.path.getsize(out)
    print(f"  wrote {out} ({size/1e6:.2f} MB, {len(files)} files)")
    if size > 50e6:
        warnings.append("tarball exceeds 50 MB; arXiv will reject it without a waiver.")

    # 6 -- clean test compile
    hdr("6. clean test compile (pdflatex only, no bibtex)")
    tdir = tempfile.mkdtemp(prefix="arxiv-test-", dir="/tmp")
    subprocess.run(["tar", "zxf", out, "-C", tdir], check=True)
    aux_prev, passed, tlog = None, False, ""
    for n in range(1, a.max_passes + 1):
        print(f"  pdflatex pass {n}")
        rc, tlog = run_pdflatex(tdir, stem, recorder=False)
        if rc != 0:
            print_errors(tlog)
            break
        aux_now = file_hash(os.path.join(tdir, stem + ".aux"))
        if n > 1 and converged(tlog, aux_prev, aux_now):
            passed = True
            print(f"  converged after {n} passes")
            break
        aux_prev = aux_now
    probs = report_warnings(tlog, "clean build") if tlog else ["no log"]
    test_pages = pages_in_log(tlog)
    if passed and probs:
        passed = False
    if passed and src_pages and test_pages != src_pages:
        print(f"  page count differs: source build {src_pages}, clean build {test_pages}")
        passed = False
    if not a.keep_test_dir and passed:
        shutil.rmtree(tdir, ignore_errors=True)
    else:
        print(f"  test dir kept at {tdir}")
    if not passed:
        print("\nGATE: FAIL -- do not submit this tarball.")
        for w in warnings:
            print("WARNING: " + w)
        sys.exit(5)
    print(f"\nGATE: PASS ({test_pages} pages, identical to source build)")

    # 7 -- metadata
    print_metadata(main_dir, stem, warnings)
    print(f"\nTARBALL: {out}")


def print_metadata(main_dir, stem, warnings):
    hdr("7. arXiv form metadata")
    full = flatten(main_dir, stem + ".tex")
    macros = simple_macros(full)
    body = full
    title = extract_title(body, macros)
    authors = extract_authors(body, macros, warnings)
    abstract = extract_abstract(body, macros, warnings)
    for label, val in (("TITLE", title), ("AUTHORS", authors), ("ABSTRACT", abstract)):
        print(f"\n----- {label} " + "-" * (60 - len(label)))
        print(val if val else f"<{label.lower()} not found -- extract manually>")
    print("-" * 67)
    for w in warnings:
        print("WARNING: " + w)


if __name__ == "__main__":
    main()
