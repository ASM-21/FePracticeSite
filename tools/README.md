# tools

`check_site.py` is a pre-launch checker for the static site. Run it from the
repo root before every deploy:

    python3 tools/check_site.py

It needs only Python 3 (and `node`, if installed, to play through the quiz).
It exits non-zero and prints one `ERROR` line per problem: internal links or
assets that 404 or cost a redirect under the `vercel.json` settings, canonical
and `og:` URLs that do not match the page's final URL, sitemap entries that are
missing or wrong, missing `lang`/title/viewport/description, duplicate ids,
images without alt text, unclosed tags, and quiz answer keys out of range.

The same check runs on GitHub for every push and pull request
(`.github/workflows/check-site.yml`).
