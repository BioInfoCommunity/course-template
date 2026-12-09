#!/usr/bin/env python3
"""Inspect WordPress course pages before importing. Never writes course files."""
import argparse
import html
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlparse
from urllib.request import Request, urlopen


class Elements(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items = []
        self.links = []
        self.text = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        marker = ' '.join(str(attrs.get(k) or '') for k in ('class', 'id', 'src', 'data-content-id'))
        if tag == 'iframe':
            kind = 'H5P activity' if 'h5p' in marker.lower() else 'iframe / embedded content'
            detail = attrs.get('title') or attrs.get('src') or 'iframe without title or source'
            self.items.append((kind, detail))
        elif tag == 'form':
            kind = 'Formidable form' if re.search(r'frm|formidable', marker, re.I) else 'form'
            self.items.append((kind, attrs.get('id') or attrs.get('action') or 'form'))
        elif tag in ('video', 'audio', 'embed', 'object', 'canvas'):
            self.items.append((f'{tag} element', attrs.get('src') or attrs.get('data') or tag))
        elif tag == 'script':
            self.items.append(('script / dynamic content', attrs.get('src') or 'inline script'))
        elif tag == 'img' and not re.match(r'^(https?:)?/', attrs.get('src') or '', re.I):
            self.items.append(('image with missing or unsupported source', attrs.get('src') or '(empty src)'))
        elif tag == 'a' and attrs.get('href'):
            self.links.append(attrs['href'])

    def handle_data(self, data):
        self.text.append(data)


def inspect(page):
    content = page.get('content', {}).get('rendered', '') or ''
    parser = Elements()
    parser.feed(content)
    # A shortcode may survive unexpanded; it needs separate manual inspection.
    for shortcode in re.findall(r'\[(?:h5p|formidable|gravityform|contact-form-7)\b[^\]]*\]', content, re.I):
        parser.items.append(('unexpanded shortcode', shortcode))
    # Some H5P instances use a div instead of an iframe.
    if re.search(r'\bh5p\b', content, re.I) and not any(k == 'H5P activity' for k, _ in parser.items):
        parser.items.append(('H5P marker', 'H5P marker in page content'))
    return parser.items


def fetch_pages(course_url):
    endpoint = course_url.rstrip('/') + '/wp-json/wp/v2/pages'
    pages = []
    number = 1
    while True:
        request = Request(endpoint + '?' + urlencode({'per_page': 100, 'page': number}), headers={'User-Agent': 'Training-course-audit/1.0'})
        with urlopen(request, timeout=30) as response:
            batch = json.load(response)
            total_pages = int(response.headers.get('X-WP-TotalPages', '1'))
        if not isinstance(batch, list):
            raise ValueError('WordPress returned an unexpected response instead of a page list')
        pages.extend(batch)
        if number >= total_pages:
            return pages
        number += 1


def report(pages):
    lines = ['# WordPress course import preflight', '',
             'Items below are candidates for manual review, not proof of a failed import.',
             'The audit inspects REST API rendered page content only; it cannot detect all dynamic or externally loaded content.',
             f'Pages inspected: {len(pages)}', '']
    groups = {}
    for page in pages:
        items = inspect(page)
        if not items:
            continue
        title = html.unescape(page.get('title', {}).get('rendered', '') or '(untitled)').replace('\n', ' ')
        url = page.get('link') or '(source URL unavailable)'
        for kind, detail in items:
            groups.setdefault(kind, []).append((title, url, str(detail).replace('\n', ' ').replace('\r', ' ')))
    total = sum(map(len, groups.values()))
    lines.extend([f'## Summary', '', f'- Pages inspected: {len(pages)}', f'- Total items flagged: {total}', ''])
    for kind, records in groups.items():
        lines.extend([f'## {kind} ({len(records)})', ''])
        for number, (title, url, detail) in enumerate(records, 1):
            lines.extend([f'### {number}. {title}', f'- **Detected:** {detail}', f'- **Source page:** {url}', ''])
    lines.append('Review each source page and the imported result, including functionality.')
    return '\n'.join(lines) + '\n'


def live_url(page_url, wp_course_url, live_course_url):
    """Map a WordPress page URL to the same relative path under the live course."""
    wp_path = urlparse(wp_course_url).path.rstrip('/') + '/'
    page_path = urlparse(page_url).path
    if not page_path.startswith(wp_path):
        return None
    relative = page_path[len(wp_path):]
    return urljoin(live_course_url.rstrip('/') + '/', relative)


def fetch_html(url):
    request = Request(url, headers={'User-Agent': 'Training-course-audit/1.0'})
    with urlopen(request, timeout=30) as response:
        return response.status, response.geturl(), response.read().decode('utf-8', 'replace')


def comparison_report(pages, wp_course_url, live_course_url):
    lines = ['# WordPress and published course comparison', '',
             'The source side is read from the WordPress REST API. The published side is checked from the returned HTML. Findings show detectable markers only; they do not confirm that interactive content works or that dynamically loaded content is absent.',
             f'WordPress course: {wp_course_url}', f'Published course: {live_course_url}', '']
    groups = {}
    checked = 0
    for page in pages:
        source_url = page.get('link') or ''
        source_items = inspect(page)
        if not source_items:
            continue
        title = html.unescape(page.get('title', {}).get('rendered', '') or '(untitled)').replace('\n', ' ')
        target = live_url(source_url, wp_course_url, live_course_url) if source_url else None
        page_results = []
        if target:
            try:
                status, final_url, content = fetch_html(target)
                checked += 1
                parser = Elements()
                parser.feed(content)
                text = ' '.join(parser.text)
                for kind, detail in source_items:
                    marker = 'H5P' if kind in ('H5P activity', 'H5P marker') else ('form' if 'form' in kind.lower() else 'iframe')
                    if marker == 'H5P':
                        found = bool(re.search(r'h5p|check answers|quiz', content + ' ' + text, re.I))
                    elif marker == 'form':
                        found = bool(re.search(r'<form\b|formidable|feedback form', content, re.I))
                    else:
                        found = bool(re.search(r'<iframe\b', content, re.I))
                    result = 'marker detected in published HTML' if found else 'marker not detected in published HTML'
                    page_results.append((kind, detail, result, status, final_url))
            except Exception as exc:
                page_results = [(kind, detail, f'page check failed: {type(exc).__name__}: {exc}', 'unavailable', target) for kind, detail in source_items]
        else:
            page_results = [(kind, detail, 'could not map source URL', 'unavailable', '') for kind, detail in source_items]
        for item in page_results:
            groups.setdefault(item[0], []).append((title, source_url, target, *item[1:]))
    flagged = sum(map(len, groups.values()))
    lines.extend(['## Summary', '', f'- Source elements flagged: {flagged}', f'- Published pages checked: {checked}', ''])
    for kind, records in groups.items():
        lines.extend([f'## {kind} ({len(records)})', ''])
        for number, (title, source_url, target, detail, result, status, final_url) in enumerate(records, 1):
            lines.extend([f'### {number}. {title}', f'- **Detected in WordPress:** {detail}', f'- **WordPress:** {source_url}', f'- **Published page:** {target or "Not mapped"}', f'- **Finding:** {result}', f'- **HTTP:** {status}' + (f'; final URL: {final_url}' if final_url else ''), ''])
    lines.extend([
                  'A marker not detected in HTML may still be loaded by JavaScript or available through a replacement link. Open the page and test the interaction before concluding it is missing.'])
    return '\n'.join(lines) + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--course-url', help='Public WordPress course URL')
    source.add_argument('--input-json', type=Path, help='Previously saved REST API page list for offline inspection')
    parser.add_argument('--output', type=Path, help='Create a report file; fails if it already exists')
    parser.add_argument('--compare-url', help='Published course base URL; adds per-page comparisons to the report')
    args = parser.parse_args()
    try:
        if args.input_json:
            with args.input_json.open(encoding='utf-8') as f:
                pages = json.load(f)
        else:
            pages = fetch_pages(args.course_url)
        if not isinstance(pages, list) or not pages:
            raise ValueError('No pages found; no complete report can be generated')
        result = comparison_report(pages, args.course_url, args.compare_url) if args.compare_url and args.course_url else report(pages)
        if args.compare_url and not args.course_url:
            raise ValueError('--compare-url requires --course-url so source pages can be mapped safely')
        if args.output:
            with args.output.open('x', encoding='utf-8') as f:
                f.write(result)
            print(f'Report written to {args.output}')
        else:
            print(result, end='')
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        print(f'Audit failed: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
