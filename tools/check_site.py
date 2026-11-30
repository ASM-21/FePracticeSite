#!/usr/bin/env python3
"""Pre-launch checker for the FE Mech Lab static site.

Run from anywhere:  python3 tools/check_site.py
Exit code 0 means no errors (warnings may still print).

It models how Vercel serves this repo with vercel.json
{"cleanUrls": true, "trailingSlash": true}:
  index.html          -> /
  quiz.html           -> /quiz/
  blog/index.html     -> /blog/
  blog/x.html         -> /blog/x/
  404.html            -> error page (not a real URL, kept out of the sitemap)
A link to /quiz or /quiz.html still works but costs a 308 redirect, so it
is reported. Files with an extension (/favicon.png) are served as is.

Checks:
  * every internal href/src resolves to a file, without a redirect
  * relative asset paths resolve correctly from the page's final URL
    (a relative "_blog.css" on /blog/x/ means /blog/x/_blog.css)
  * canonical, og:url, og:image, twitter:image and JSON-LD URLs
  * sitemap.xml lists every real page, in final URL form, and nothing else
  * robots.txt points at the sitemap
  * lang, title, meta viewport, meta description on every page
  * duplicate ids, <img> without alt, unclosed or stray tags
  * quiz.html answer keys are in range and every subject has a weight
    and focus text (runs the quiz script with node when node is present)
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = "https://femechlab.com"
SKIP_DIRS = {".git", "tools", ".github", "node_modules"}
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
        "meta", "source", "track", "wbr"}
# Tags whose end tag HTML lets you omit; skipped by the balance check.
OPTIONAL_END = {"p", "li", "dt", "dd", "tr", "td", "th", "thead", "tbody",
                "tfoot", "option", "colgroup"}

errors, warnings = [], []


def err(page, msg):
    errors.append(f"{page}: {msg}")


def warn(page, msg):
    warnings.append(f"{page}: {msg}")


def load_config():
    try:
        with open(os.path.join(ROOT, "vercel.json")) as f:
            cfg = json.load(f)
    except (OSError, ValueError) as e:
        err("vercel.json", f"cannot read: {e}")
        cfg = {}
    return bool(cfg.get("cleanUrls")), bool(cfg.get("trailingSlash"))


CLEAN, SLASH = load_config()


def html_files():
    out = []
    for d, dirs, files in os.walk(ROOT):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
        for fn in files:
            if fn.endswith(".html"):
                out.append(os.path.relpath(os.path.join(d, fn), ROOT).replace(os.sep, "/"))
    return sorted(out)


def served_path(rel):
    """Final URL path Vercel serves a repo HTML file at."""
    if not CLEAN:
        return "/" + rel
    p = rel[:-5]  # drop .html
    if p == "index":
        return "/"
    if p.endswith("/index"):
        p = p[:-6]
    return "/" + p + ("/" if SLASH else "")


def resolve(path):
    """Map a URL path to (repo file or None, note). note says why it redirects."""
    if not path.startswith("/"):
        path = "/" + path
    last = path.rsplit("/", 1)[-1]
    has_ext = "." in last
    note = None
    if has_ext:
        f = path.lstrip("/")
        if CLEAN and f.endswith(".html"):
            note = "308 redirect: cleanUrls strips .html"
        return (f if os.path.isfile(os.path.join(ROOT, f)) else None), note
    if path != "/" and SLASH and not path.endswith("/"):
        note = "308 redirect: trailingSlash adds a slash"
    if path != "/" and not SLASH and path.endswith("/"):
        note = "308 redirect: trailingSlash false removes the slash"
    p = path.strip("/")
    cands = ["index.html"] if p == "" else ([p + ".html", p + "/index.html"] if CLEAN
                                            else [p + "/index.html"])
    for c in cands:
        if os.path.isfile(os.path.join(ROOT, c)):
            return c, note
    return None, note


class Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.refs, self.ids, self.metas, self.links = [], [], {}, {}
        self.stack, self.problems, self.lang = [], [], None
        self.title, self._in_title, self.imgs_no_alt = "", False, 0
        self.jsonld, self._in_jsonld, self._buf = [], False, ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        line = self.getpos()[0]
        if tag == "html":
            self.lang = a.get("lang")
        if "id" in a:
            self.ids.append((a["id"], line))
        for key in ("href", "src"):
            if a.get(key) is not None and tag in ("a", "link", "script", "img", "source", "iframe"):
                self.refs.append((tag, a.get("rel", ""), a[key], line))
        if tag == "img" and "alt" not in a:
            self.imgs_no_alt += 1
            self.problems.append(f"line {line}: <img> without alt")
        if tag == "meta":
            k = a.get("name") or a.get("property")
            if k:
                self.metas[k] = a.get("content", "")
        if tag == "link" and a.get("rel"):
            self.links[a["rel"]] = a.get("href", "")
        if tag == "title":
            self._in_title = True
        if tag == "script" and a.get("type") == "application/ld+json":
            self._in_jsonld, self._buf = True, ""
        if tag not in VOID:
            self.stack.append((tag, line))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID and self.stack and self.stack[-1][0] == tag:
            self.stack.pop()

    def handle_endtag(self, tag):
        line = self.getpos()[0]
        if tag == "title":
            self._in_title = False
        if tag == "script" and self._in_jsonld:
            self._in_jsonld = False
            self.jsonld.append((self._buf, line))
        if tag in VOID:
            return
        if not any(t == tag for t, _ in self.stack):
            self.problems.append(f"line {line}: stray </{tag}>")
            return
        while self.stack:
            t, l = self.stack.pop()
            if t == tag:
                break
            if t not in OPTIONAL_END:
                self.problems.append(f"line {l}: <{t}> not closed before </{tag}> at line {line}")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._in_jsonld:
            self._buf += data


def check_url(page, url, base, what):
    """Check one URL found on page. base is the page's absolute final URL."""
    if not url or url.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
        return
    absu = urljoin(base, url)
    u = urlparse(absu)
    if u.netloc and u.netloc != urlparse(SITE).netloc:
        return  # external
    f, note = resolve(u.path)
    if f is None:
        err(page, f"{what} {url!r} -> {u.path} does not exist in the repo (404)")
    elif note:
        err(page, f"{what} {url!r} -> {note}; link to the final form instead")


def expect_self(page, label, value, want):
    if not value:
        err(page, f"missing {label}")
    elif value != want:
        err(page, f"{label} is {value!r}, expected {want!r}")


def check_page(rel):
    path = os.path.join(ROOT, rel)
    with open(path, encoding="utf-8") as fh:
        src = fh.read()
    p = Page()
    p.feed(src)
    p.close()
    is404 = rel == "404.html"
    final = served_path(rel)
    base = SITE + final

    if not src.lstrip().lower().startswith("<!doctype html>"):
        err(rel, "missing <!DOCTYPE html>")
    if not p.lang:
        err(rel, "missing lang on <html>")
    if not p.title.strip():
        err(rel, "missing <title>")
    if "width=device-width" not in p.metas.get("viewport", ""):
        err(rel, "missing meta viewport")
    if not p.metas.get("description", "").strip():
        err(rel, "missing meta description")
    for prob in p.problems:
        err(rel, prob)
    for t, l in p.stack:
        if t not in OPTIONAL_END and t not in ("html", "body", "head"):
            err(rel, f"line {l}: <{t}> never closed")
    seen = {}
    for i, l in p.ids:
        if i in seen:
            err(rel, f"duplicate id {i!r} (lines {seen[i]} and {l})")
        seen.setdefault(i, l)

    for tag, relattr, url, line in p.refs:
        if tag == "link" and relattr in ("canonical", "preconnect", "dns-prefetch"):
            continue
        check_url(rel, url, base, f"line {line}: <{tag}>")

    if is404:
        if "noindex" not in p.metas.get("robots", ""):
            warn(rel, "404 page has no robots noindex")
        return final, False

    expect_self(rel, "canonical", p.links.get("canonical"), base)
    if "og:url" in p.metas:
        expect_self(rel, "og:url", p.metas["og:url"], base)
    for k in ("og:image", "twitter:image"):
        v = p.metas.get(k)
        if v is None:
            continue
        if not v.startswith(SITE + "/"):
            err(rel, f"{k} must be an absolute {SITE}/ URL, got {v!r}")
        else:
            check_url(rel, v, base, k)
    for buf, line in p.jsonld:
        try:
            data = json.loads(buf)
        except ValueError as e:
            err(rel, f"JSON-LD ending line {line} does not parse: {e}")
            continue
        main = (data.get("mainEntityOfPage") or {}).get("@id")
        if main and main != base:
            err(rel, f"JSON-LD mainEntityOfPage @id {main!r}, expected {base!r}")
    return final, True


def check_sitemap(pages):
    sm = os.path.join(ROOT, "sitemap.xml")
    if not os.path.isfile(sm):
        err("sitemap.xml", "missing")
        return
    locs = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", open(sm, encoding="utf-8").read())
    want = {SITE + final for final, indexable in pages if indexable}
    for loc in locs:
        u = urlparse(loc)
        if loc not in want:
            f, note = resolve(u.path)
            why = "404" if f is None else (note or "not a canonical page URL")
            err("sitemap.xml", f"<loc>{loc}</loc>: {why}")
    if len(locs) != len(set(locs)):
        err("sitemap.xml", "duplicate <loc> entries")
    for missing in sorted(want - set(locs)):
        err("sitemap.xml", f"page missing from sitemap: {missing}")


def check_robots():
    rp = os.path.join(ROOT, "robots.txt")
    if not os.path.isfile(rp):
        warn("robots.txt", "missing")
        return
    m = re.search(r"(?im)^sitemap:\s*(\S+)", open(rp, encoding="utf-8").read())
    if not m:
        warn("robots.txt", "no Sitemap: line")
    elif m.group(1) != SITE + "/sitemap.xml":
        err("robots.txt", f"Sitemap points at {m.group(1)}")


QUIZ_HARNESS = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[2], 'utf8');
const m = src.match(/<script>([\s\S]*?)<\/script>/);
const el = () => ({ style: {}, classList: { add(){}, remove(){}, toggle(){} },
  set innerHTML(v){}, get innerHTML(){ return ''; }, appendChild(){},
  querySelector(){ return el(); }, addEventListener(){}, textContent: '' });
const els = {};
global.document = { getElementById: id => (els[id] = els[id] || el()),
  querySelectorAll: () => [], querySelector: () => el(), createElement: el };
global.window = { scrollTo(){}, location: {} };
global.setTimeout = () => {};
const run = new Function(m[1] + '; return {QUESTIONS, SUBJECT_WEIGHTS, start, select, next};');
const q = run();
const out = { n: q.QUESTIONS.length, problems: [], perfect: null, zero: null, subjects: {} };
q.QUESTIONS.forEach((x, i) => {
  if (!Array.isArray(x.options) || x.options.length !== 4) out.problems.push(`Q${i+1}: needs 4 options`);
  if (!(Number.isInteger(x.correct) && x.correct >= 0 && x.correct < x.options.length))
    out.problems.push(`Q${i+1}: correct index ${x.correct} out of range`);
  if (!(x.subject in q.SUBJECT_WEIGHTS)) out.problems.push(`Q${i+1}: subject ${x.subject} has no weight`);
  if (!src.includes(`"${x.subject}": "`)) out.problems.push(`Q${i+1}: subject ${x.subject} has no focus text`);
  out.subjects[x.subject] = (out.subjects[x.subject] || 0) + 1;
});
// Play the quiz twice: all right, then all wrong.
for (const mode of ['perfect', 'zero']) {
  q.start();
  q.QUESTIONS.forEach(x => { q.select(mode === 'perfect' ? x.correct : (x.correct + 1) % 4); q.next(); q.next(); });
  out[mode] = els.total.textContent;
}
console.log(JSON.stringify(out));
"""


def check_quiz():
    qp = os.path.join(ROOT, "quiz.html")
    if not os.path.isfile(qp):
        return
    node = shutil.which("node")
    if not node:
        warn("quiz.html", "node not found; skipped running the quiz script")
        return
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as t:
        t.write(QUIZ_HARNESS)
    try:
        r = subprocess.run([node, t.name, qp], capture_output=True, text=True, timeout=30)
    finally:
        os.unlink(t.name)
    if r.returncode != 0:
        err("quiz.html", f"quiz script failed under node: {r.stderr.strip()[-400:]}")
        return
    out = json.loads(r.stdout)
    for prob in out["problems"]:
        err("quiz.html", prob)
    if str(out["perfect"]) != str(out["n"]):
        err("quiz.html", f"all-correct run scored {out['perfect']} of {out['n']}")
    if str(out["zero"]) != "0":
        err("quiz.html", f"all-wrong run scored {out['zero']}")
    src = open(qp, encoding="utf-8").read()
    for m in re.finditer(r"/\s*(\d+)\s*<", src):
        if m.group(1) != str(out["n"]):
            warn("quiz.html", f"score card says / {m.group(1)} but the quiz has {out['n']} questions")
    print(f"quiz.html: {out['n']} questions, subjects {out['subjects']}, "
          f"all-right run {out['perfect']}, all-wrong run {out['zero']}")


def main():
    pages = [check_page(rel) for rel in html_files()]
    check_sitemap(pages)
    check_robots()
    check_quiz()
    for w in warnings:
        print("WARN ", w)
    for e in errors:
        print("ERROR", e)
    print(f"{len(pages)} pages checked: {len(errors)} errors, {len(warnings)} warnings")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
