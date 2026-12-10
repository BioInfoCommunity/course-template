# course-template

Shared layout, scripts and GitHub workflows for BioInfoCommunity course sites.
Course repos only keep their content and `_data/<lang>.yml`.

## Contents

- `_layouts/default.html` – page layout
- `_config.yml` – base Jekyll config
- `scripts/` – navigation generator, PR lint and WordPress sync
- `.github/workflows/` – reusable deploy and lint workflows

## Using it in a course

`.github/workflows/deploy.yml` in the course repo:

```yaml
on:
  push:
    branches: [main]
jobs:
  deploy:
    uses: BioInfoCommunity/course-template/.github/workflows/deploy.yml@main
    with:
      lang: en
    permissions:
      contents: write
```

Besides the usual course fields, `_data/<lang>.yml` needs `course.image` and a
`languages` list (`code` + `name`) for the language menu.

Optional: `course.space_url` (and `course.space_text`) adds a link to the course's
community space before the hero kicker, e.g. "AlphaFold & structural biology | Online tutorial".

## Preview a course locally

With Docker running, build and serve a temporary copy of a course using the
current template checkout. The script does not change the course repository;
press Ctrl-C to stop the preview and remove the temporary files.

```sh
scripts/preview-course.sh /path/to/course-repo
```

The default language folder is `en` and the default port is `4020`. Override
them with `--lang pt` or `--port 4021` if needed.

To import pages from WordPress into a new directory, install the dependencies and run:

```sh
python3 -m pip install -r requirements.txt
python3 scripts/sync_wp_pages.py https://www.ebi.ac.uk/training/online/courses/<course>/ \
  --output-dir /path/to/new-course-directory --report /path/to/new-import-report.md
```

Both paths must be new; the report must be outside the output directory. The import retains video and iframe HTML, converts YouTube embeds to youtube-nocookie.com, and records each item in the report. H5P embeds are used only when the public embed response and resizer are available; otherwise a link to the original page is provided. Review rendered content and functionality before publication.

## Inspect a course before importing

Run the read-only preflight before importing a new course:

```sh
python3 scripts/audit_wp_pages.py --course-url https://www.ebi.ac.uk/training/online/courses/<course>/ --output course-preflight.md
```

The report lists candidate H5P activities, forms, iframes, media, scripts, shortcodes and images with missing or unsupported sources by source page. These are items to compare manually with the imported course, not confirmed failures. The audit inspects the WordPress REST API's rendered page content only and cannot find every dynamically loaded item. It does not create or modify course files. The output file must not already exist. For an offline audit of an existing API response, use `--input-json pages.json` instead of `--course-url`.

To compare flagged WordPress elements with the corresponding published course pages, add the published course base URL:

```sh
python3 scripts/audit_wp_pages.py \
  --course-url https://www.ebi.ac.uk/training/online/courses/<course>/ \
  --compare-url https://www.bioinfotraining-community.org/<repository>/en/ \
  --output course-comparison.md
```

The comparison checks the mapped published page's returned HTML for detectable H5P, form and iframe markers and records its HTTP status and final URL. A missing marker is not proof that a feature is unavailable: JavaScript-loaded content and replacement links need a browser check.
