#!/usr/bin/env python3
"""
Export WordPress pages into a nested folder structure using sibling-position numbering.

Features:
- Fetches pages from WP REST API (handles pagination)
- Builds parent->children map
- Sorts siblings by (menu_order, title)
- Assigns each sibling an index in steps of 10 (010, 020, ...) and zero-pads (min width 3)
- Creates directories for pages that have children; parent content goes to index.md
- Child pages (leaf pages) are saved as prefixed files: 010-slug.md
- Converts HTML -> Markdown using markdownify; figures, boxes and Mol* 3D viewers stay as HTML
- Adds Jekyll front matter (layout + title) to every page
- Local-only: writes to a new output directory and a separate import report

Usage:
  python sync_wp_pages.py https://www.ebi.ac.uk/training/online/courses/<course>/ --output-dir <new-dir> --report <new-report.md>
"""

import html
import argparse
import json
import re
import requests
import sys
import unicodedata
from urllib.parse import unquote, urljoin, urlparse, urlunparse
from pathlib import Path
import markdownify
from bs4 import BeautifulSoup


# Markdown cannot express everything the WordPress pages use. These blocks are
# kept as HTML so they render exactly as on WordPress; the rest becomes Markdown.

# Mol* 3D viewers, pasted in WordPress as whole HTML documents.
MOLSTAR_BLOCK = re.compile(r"<!DOCTYPE html>(?:(?!</html>).)*?molstar\.js.*?</html>", re.S | re.I)
MOLSTAR_WRAPPER = re.compile(r"<!DOCTYPE[^>]*>|</?(?:html|head|body)[^>]*>|<meta[^>]*>|<title>.*?</title>"
                             r"|<link[^>]*rel=\"icon\"[^>]*>|<!-- __MOLSTAR_ANALYTICS__ -->", re.S | re.I)
# Figures: an image in a styled <div> (size, centring), optionally followed by its caption.
FIGURE_BLOCK = re.compile(r"<div style=\"[^\"]*\">\s*<img[^>]*>\s*</div>(?:\s*<figcaption.*?</figcaption>)?", re.S | re.I)
# Broken images in WordPress (no real URL in src) show nothing; drop them.
BROKEN_IMAGE = re.compile(r"<img(?![^>]*\bsrc=\"(?:https?:)?/)[^>]*>", re.I)
# Boxes: WordPress tables with a single cell, used to frame a block of text.
BOX_BLOCK = re.compile(r"<figure class=\"wp-block-table\">\s*<table[^>]*>\s*<tbody>\s*<tr>\s*<td>"
                       r"((?:(?!</td>).)*)</td>\s*</tr>\s*</tbody>\s*</table>\s*</figure>", re.S | re.I)


def keep_molstar(match):
    block = MOLSTAR_WRAPPER.sub("", match.group(0))
    return f'<div class="molstar-viewer">\n{block}\n</div>'


def keep_box(match):
    return f'<div class="vf-box vf-box--outline">\n<p>{match.group(1).strip()}</p>\n</div>'


def h5p_metadata(page_url):
    """Read the embed URL and resizer from the public H5P integration on this page."""
    try:
        response = requests.get(page_url, timeout=20)
        response.raise_for_status()
        match = re.search(r'H5PIntegration\s*=\s*(\{.*?\});', response.text, re.S)
        return json.loads(match.group(1)).get('contents', {}) if match else {}
    except (requests.RequestException, ValueError):
        return {}


def checked_embed(url, page_url):
    """Only accept embed endpoints on the source origin and reject unavailable pages."""
    target = urlparse(urljoin(page_url, url))
    source = urlparse(page_url)
    if target.scheme != 'https' or target.netloc != source.netloc:
        return False, 'Embed URL is not HTTPS on the source host'
    try:
        response = requests.get(target.geturl(), timeout=20)
        response.raise_for_status()
        if urlparse(response.url).netloc != source.netloc:
            return False, 'Embed redirected to another host'
        if 'content unavailable' in response.text.lower() or not re.search(r'h5p', response.text, re.I):
            return False, 'Embed response is unavailable or is not identifiable as H5P'
        return True, 'Embed endpoint returned H5P content; browser review required'
    except requests.RequestException as exc:
        return False, f'Embed check failed: {exc}'


def to_markdown(html_content, page_url='', report=None):
    """Convert page HTML to Markdown, keeping what Markdown cannot express as HTML."""
    kept = []

    def keep(transform):
        def replace(match):
            block = transform(match)
            block = "\n".join(line for line in block.splitlines() if line.strip())
            if "{{" in block or "{%" in block:
                block = f"{{% raw %}}\n{block}\n{{% endraw %}}"
            kept.append(block)
            return f"<p>KEPTHTMLBLOCK{len(kept) - 1}</p>"
        return replace

    html_content = BROKEN_IMAGE.sub("", html_content)
    html_content = MOLSTAR_BLOCK.sub(keep(keep_molstar), html_content)
    html_content = FIGURE_BLOCK.sub(keep(lambda m: m.group(0)), html_content)
    html_content = BOX_BLOCK.sub(keep(keep_box), html_content)

    soup = BeautifulSoup(html_content, 'html.parser')
    entries = report if report is not None else []
    metadata = h5p_metadata(page_url) if soup.select('iframe.h5p-iframe') and page_url else {}
    for tag in list(soup.find_all(['iframe', 'video'])):
        if tag.parent is None:
            continue
        kind = 'video' if tag.name == 'video' else 'iframe'
        detail = tag.get('title') or tag.get('src') or tag.get('data-src') or kind
        status, note = 'inserted', ''
        if tag.name == 'iframe' and 'h5p-iframe' in tag.get('class', []):
            kind = 'H5P'
            info = metadata.get('cid-' + str(tag.get('data-content-id', '')), {})
            embed_url = info.get('url', '')
            ok, note = checked_embed(embed_url, page_url) if embed_url else (False, 'No public embed URL found')
            if embed_url:
                note += f'; embed URL: {urljoin(page_url, embed_url)}'
            if ok:
                embed = soup.new_tag('iframe', src=urljoin(page_url, embed_url), title=tag.get('title', 'H5P activity'))
                embed['width'], embed['height'], embed['allowfullscreen'] = '100%', '500', ''
                resizer = BeautifulSoup(info.get('resizeCode', ''), 'html.parser').find('script')
                if resizer and urlparse(urljoin(page_url, resizer.get('src', ''))).netloc == urlparse(page_url).netloc:
                    resizer['src'] = urljoin(page_url, resizer['src'])
                    block = str(embed) + '\n' + str(resizer)
                else:
                    ok, note = False, 'No trusted H5P resizer URL found'
            if not ok:
                status = 'fallback link'
                block = f'<p><a href="{html.escape(page_url, quote=True)}">View this activity on EMBL-EBI Training</a></p>'
        else:
            for element in [tag] + tag.find_all(['source', 'track']):
                src = element.get('src') or element.get('data-src')
                if src:
                    absolute = urljoin(page_url, src)
                    parsed = urlparse(absolute)
                    if parsed.scheme not in ('https', 'http'):
                        continue
                    if element.name == 'iframe' and parsed.hostname in ('youtube.com', 'www.youtube.com', 'www.youtube-nocookie.com') and parsed.path.startswith('/embed/'):
                        absolute = urlunparse(parsed._replace(scheme='https', netloc='www.youtube-nocookie.com'))
                    element['src'] = absolute
                    element.attrs.pop('data-src', None)
            if tag.name == 'iframe' and urlparse(tag.get('src', '')).scheme not in ('https', 'http'):
                status, note = 'review', 'Iframe has no valid HTTP(S) source URL'
                block = f'<p><a href="{html.escape(page_url, quote=True)}">View embedded content on the source page</a></p>'
            else:
                block = str(tag)
        entries.append({'page': page_url, 'type': kind, 'detected': detail, 'status': status, 'note': note})
        placeholder = soup.new_tag('p')
        placeholder.string = f'KEPTHTMLBLOCK{len(kept)}'
        kept.append(block)
        tag.replace_with(placeholder)
    html_content = str(soup)

    md = markdownify.markdownify(html_content, heading_style="ATX", sub_symbol="<sub>", sup_symbol="<sup>")
    for i, block in enumerate(kept):
        md = md.replace(f"KEPTHTMLBLOCK{i}", block, 1)
    return md


def pages_api_url(course_url):
    """Build the WP REST pages endpoint from the course URL."""
    return course_url.rstrip("/") + "/wp-json/wp/v2/pages"


def fetch_pages(api_url):
    pages = []
    page_num = 1
    while True:
        print(f"Fetching page {page_num}...")
        resp = requests.get(api_url, params={"per_page": 100, "page": page_num}, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        if not data:
            break
        pages.extend(data)
        if page_num >= int(resp.headers.get('X-WP-TotalPages', '1')):
            break
        page_num += 1
    return pages


def build_by_parent(pages):
    by_parent = {}
    for p in pages:
        parent_id = p.get("parent", 0)
        by_parent.setdefault(parent_id, []).append(p)
    return by_parent


# Greek letters are common in protein structure titles (α-helix, β-sheet)
GREEK_LETTERS = {
    "α": "alpha", "β": "beta", "γ": "gamma", "δ": "delta",
    "ε": "epsilon", "κ": "kappa", "λ": "lambda", "π": "pi",
}


def sanitize_filename(name):
    # WP slugs are URL-encoded (e.g. %ce%b1 for α); decode and transliterate first
    name = unquote(name)
    for letter, spelled in GREEK_LETTERS.items():
        name = name.replace(letter, spelled)
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    # keep alnum, space, -, _
    cleaned = "".join(c for c in name if c.isalnum() or c in (" ", "-", "_")).strip()
    return cleaned.replace(" ", "-")


def front_matter(title):
    """Return Jekyll front matter with a YAML-safe single-quoted title."""
    quoted = title.replace("'", "''")
    return f"---\nlayout: default\ntitle: '{quoted}'\n---\n\n"


def build_index_maps(by_parent):
    """
    For each parent group, sort children and assign indices in steps of 10
    (10, 20, 30, ...) so pages can be inserted later without renumbering.
    Returns:
      index_map: { page_id: index_int }
      padding_map: { page_id: width_int }  (width used for zero-padding)
    """
    index_map = {}
    padding_map = {}

    for parent_id, children in by_parent.items():
        # sort children by (menu_order, title)
        sorted_children = sorted(
            children,
            key=lambda x: (x.get("menu_order", 0), x.get("title", {}).get("rendered", "").lower())
        )
        n = len(sorted_children)
        width = max(3, len(str(n * 10)))  # min width 3 (e.g., 010-)
        for pos, child in enumerate(sorted_children, start=1):
            pid = child["id"]
            index_map[pid] = pos * 10
            padding_map[pid] = width

    return index_map, padding_map


def prefix_for(page_id, index_map, padding_map):
    """Return prefix like '010-' or '' if not in map."""
    if page_id in index_map:
        width = padding_map.get(page_id, 3)
        return f"{index_map[page_id]:0{width}d}-"
    return ""


def write_page(page, by_parent, index_map, padding_map, base_dir, report):
    """
    Recursively write page and its children under base_dir.
    If page has children -> create directory named <prefix><slug>/ and write parent content to index.md
    If no children -> write <prefix><slug>.md under base_dir
    """
    pid = page["id"]
    slug = page.get("slug", f"page-{pid}")
    title = html.unescape(page.get("title", {}).get("rendered", "")).strip()
    html_content = page.get("content", {}).get("rendered", "")
    first_entry = len(report)
    md_content = to_markdown(html_content, page.get('link', ''), report)

    children = sorted(
        by_parent.get(pid, []),
        key=lambda x: (x.get("menu_order", 0), x.get("title", {}).get("rendered", "").lower())
    )

    prefix = prefix_for(pid, index_map, padding_map)
    safe_slug = sanitize_filename(slug)

    if children:
        # create directory with prefix, write parent content to index.md
        page_dir = base_dir / f"{prefix}{safe_slug}"
        page_dir.mkdir(parents=True, exist_ok=True)
        filepath = page_dir / "index.md"
    else:
        # leaf page: write prefixed markdown file in base_dir
        page_dir = base_dir
        page_dir.mkdir(parents=True, exist_ok=True)
        filepath = page_dir / f"{prefix}{safe_slug}.md"

    # Write the markdown file (parent content or leaf content)
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(f"{front_matter(title)}# {title}\n\n{md_content}")
    for entry in report[first_entry:]:
        entry['file'] = str(filepath)

    print(f"✅ Created: {filepath}")

    # Process children recursively
    for child in children:
        write_page(child, by_parent, index_map, padding_map, page_dir, report)


def main():
    parser = argparse.ArgumentParser(description='Import a WordPress course into a new directory.')
    parser.add_argument('course_url')
    parser.add_argument('--output-dir', required=True, help='New directory for imported pages')
    parser.add_argument('--report', required=True, help='New report file, outside the output directory')
    parser.add_argument('--compare-url', help='Optional published course base URL for review links')
    args = parser.parse_args()
    base_dir = Path(args.output_dir).resolve()
    report_path = Path(args.report).resolve()
    if base_dir.exists() or report_path.exists() or base_dir in report_path.parents:
        parser.error('Output directory and report must not exist; report must be outside the output directory')
    pages = fetch_pages(pages_api_url(args.course_url))
    if not pages:
        print("No pages fetched. Exiting.")
        return

    by_parent = build_by_parent(pages)
    index_map, padding_map = build_index_maps(by_parent)

    # Top-level pages are those with parent == 0
    top_pages = sorted(
        by_parent.get(0, []),
        key=lambda x: (x.get("menu_order", 0), x.get("title", {}).get("rendered", "").lower())
    )

    base_dir.mkdir(parents=True, exist_ok=False)
    report = []

    for page in top_pages:
        write_page(page, by_parent, index_map, padding_map, base_dir, report)

    with report_path.open('x', encoding='utf-8') as f:
        f.write('# WordPress import report\n\n')
        f.write(f'Total elements: {len(report)}\n\n')
        for kind in sorted({item['type'] for item in report}):
            f.write(f"- {kind}: {sum(item['type'] == kind for item in report)}\n")
        f.write('\n')
        for index, item in enumerate(report, 1):
            f.write(f"## {index}. {item['type']}: {item['detected']}\n\n")
            for key in ('page', 'file', 'status', 'note'):
                f.write(f"- **{key.title()}:** {item.get(key, '')}\n")
            if args.compare_url and item['page'].startswith(args.course_url.rstrip('/') + '/'):
                relative = item['page'][len(args.course_url.rstrip('/')):].lstrip('/')
                f.write(f"- **Published page (unverified):** {urljoin(args.compare_url.rstrip('/') + '/', relative)}\n")
            f.write('\n')

    print(f"\n🎉 Export complete. Pages written to '{base_dir}'.")


if __name__ == "__main__":
    main()
