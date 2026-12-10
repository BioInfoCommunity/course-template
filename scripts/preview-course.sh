#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'USAGE'
Usage: scripts/preview-course.sh <course-repo-path> [--lang LANG] [--port PORT]

Build and serve a temporary local preview using Docker, Jekyll 4.3+, and the
course-template checkout that contains this script. Press Ctrl-C to stop; the
temporary site is removed automatically.

Options:
  --lang LANG  Language folder to preview (default: en)
  --port PORT  Host port (default: 4020)
USAGE
}

if (($# == 0)); then
  usage >&2
  exit 2
fi
if [[ "$1" == "-h" || "$1" == "--help" ]]; then
  usage
  exit 0
fi

COURSE_REPO_PATH=$1
shift
COURSE_LANG=en
PREVIEW_PORT=4020

while (($#)); do
  case "$1" in
    --lang)
      if (($# < 2)); then
        echo "Missing value for --lang" >&2
        usage >&2
        exit 2
      fi
      COURSE_LANG=$2
      shift 2
      ;;
    --port)
      if (($# < 2)); then
        echo "Missing value for --port" >&2
        usage >&2
        exit 2
      fi
      PREVIEW_PORT=$2
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ ! -d "$COURSE_REPO_PATH" ]]; then
  echo "Course repository directory not found: $COURSE_REPO_PATH" >&2
  exit 1
fi
COURSE_DIR=$(cd -- "$COURSE_REPO_PATH" && pwd -P)

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
TEMPLATE_DIR=$(cd -- "$SCRIPT_DIR/.." && pwd -P)

if [[ ! "$COURSE_LANG" =~ ^[A-Za-z0-9_-]+$ ]]; then
  echo "Invalid language folder: $COURSE_LANG" >&2
  exit 2
fi
if [[ ! "$PREVIEW_PORT" =~ ^[0-9]{1,5}$ ]] || ((10#$PREVIEW_PORT < 1024 || 10#$PREVIEW_PORT > 65535)); then
  echo "Port must be a number between 1024 and 65535: $PREVIEW_PORT" >&2
  exit 2
fi

for required_file in "$TEMPLATE_DIR/_config.yml" "$TEMPLATE_DIR/scripts/generateNavigation.js"; do
  if [[ ! -f "$required_file" ]]; then
    echo "Missing course-template file: $required_file" >&2
    exit 1
  fi
done
if [[ ! -d "$TEMPLATE_DIR/_layouts" ]]; then
  echo "Missing course-template _layouts directory" >&2
  exit 1
fi
if [[ ! -d "$COURSE_DIR/_data" ]]; then
  echo "Course repo must contain _data/<lang>.yml" >&2
  exit 1
fi

shopt -s nullglob
COURSE_DATA_FILES=("$COURSE_DIR"/_data/*.yml)
shopt -u nullglob
if ((${#COURSE_DATA_FILES[@]} == 0)); then
  echo "No YAML course data files found in $COURSE_DIR/_data" >&2
  exit 1
fi

for command_name in docker rsync; do
  if ! command -v "$command_name" >/dev/null 2>&1; then
    echo "Required command not found: $command_name" >&2
    exit 1
  fi
done
if ! docker info >/dev/null 2>&1; then
  echo "Docker is installed but its engine is not available. Start Docker Desktop and retry." >&2
  exit 1
fi

PREVIEW_TMP_DIR=$(mktemp -d "${TMPDIR:-/tmp}/course-preview.XXXXXX")
SITE_DIR="$PREVIEW_TMP_DIR/site"
PREVIEW_CONTAINER="course-preview-${PREVIEW_TMP_DIR##*.}"
cleanup() {
  docker rm -f "$PREVIEW_CONTAINER" >/dev/null 2>&1 || true
  if [[ -n "${PREVIEW_TMP_DIR:-}" && -d "$PREVIEW_TMP_DIR" ]]; then
    rm -rf "$PREVIEW_TMP_DIR"
  fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

mkdir -p "$SITE_DIR/$COURSE_LANG" "$SITE_DIR/_data" "$SITE_DIR/_layouts"

# Copy source to a disposable site so navigation generation cannot edit the course repo.
rsync -a \
  --exclude='.git/' \
  --exclude='.github/' \
  --exclude='_data/' \
  --exclude='_config.yml' \
  --exclude='README.md' \
  --exclude='scripts/' \
  --exclude='*.py' \
  --exclude='.DS_Store' \
  --exclude='.env*' \
  --exclude='_site/' \
  --exclude='Gemfile' \
  --exclude='Gemfile.lock' \
  "$COURSE_DIR/" "$SITE_DIR/$COURSE_LANG/"
cp "${COURSE_DATA_FILES[@]}" "$SITE_DIR/_data/"
cp "$TEMPLATE_DIR/_config.yml" "$SITE_DIR/_config.yml"
cp -R "$TEMPLATE_DIR/_layouts/." "$SITE_DIR/_layouts/"

PREVIEW_CONFIG_FILES=_config.yml
if [[ -f "$COURSE_DIR/_config.yml" ]]; then
  cp "$COURSE_DIR/_config.yml" "$SITE_DIR/_config.course.yml"
  PREVIEW_CONFIG_FILES+=,_config.course.yml
fi

cat > "$SITE_DIR/Gemfile" <<'GEMFILE'
source "https://rubygems.org"
gem "jekyll", "~> 4.3"
GEMFILE

echo "Generating navigation in a temporary copy of the course..."
docker run --rm \
  -v "$SITE_DIR:/site" \
  -v "$TEMPLATE_DIR:/template:ro" \
  -w /site \
  node:20 \
  sh -lc 'mkdir -p /tmp/nav-deps && cd /tmp/nav-deps && npm init -y >/dev/null && npm install --no-audit --no-fund --no-save js-yaml >/dev/null && cd /site && NODE_PATH=/tmp/nav-deps/node_modules node /template/scripts/generateNavigation.js >/dev/null'

echo "Starting the Jekyll preview. Press Ctrl-C to stop it."
printf 'Preview URL: http://localhost:%s/%s/\n' "$PREVIEW_PORT" "$COURSE_LANG"
docker run --rm \
  --name "$PREVIEW_CONTAINER" \
  -p "127.0.0.1:${PREVIEW_PORT}:4000" \
  -v "$SITE_DIR:/site" \
  -w /site \
  -e "PREVIEW_CONFIG_FILES=$PREVIEW_CONFIG_FILES" \
  ruby:3.1 \
  sh -lc 'bundle config set path /tmp/course-preview-bundle && bundle install && bundle exec jekyll serve --host 0.0.0.0 --port 4000 --config "$PREVIEW_CONFIG_FILES"'
