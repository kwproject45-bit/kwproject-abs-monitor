#!/usr/bin/env bash
# PC(국내 회선)에서 수집한 뒤 GitHub에 올려 사이트를 갱신한다.
#   ./run_local.sh                (평소)
#   ./run_local.sh --backfill 60  (처음 한 번)
set -euo pipefail
cd "$(dirname "$0")"
git pull --rebase --autostash
python3 -m collector.build "$@"
git add data/store.json site/data.js
if git diff --cached --quiet; then echo "변경 없음"; exit 0; fi
git commit -m "data: PC 수집 $(date '+%Y-%m-%d %H:%M')"
git push
