#!/usr/bin/env bash
# 커밋하려는 파일에 올리면 안 되는 것이 있으면 커밋을 막는다.
#   1) 올리면 안 되는 파일 (내려받은 문서, 색인, 실제 설정, 키 파일)
#   2) 비밀값처럼 생긴 글 (개인 키, API 키, 토큰, 주소 안의 비밀번호)
# 걸린 글은 출력하지 않는다. 파일 이름, 줄 번호, 종류만 출력한다.
# 검사에서 빼야 하는 줄에는 secret-check:allow 를 적는다.
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"

SELF="scripts/check-secrets.sh"
fail=0

names=(
  "개인 키"
  "AWS 액세스 키"
  "Google API 키"
  "GitHub 토큰"
  "Slack 토큰"
  "Anthropic · OpenAI 키"
  "Notion 토큰"
  "Atlassian 토큰"
  "주소 안의 비밀번호"
  "비밀번호 · 키 대입"
)
patterns=(
  '-----BEGIN [A-Z ]*PRIVATE KEY-----'
  '(AKIA|ASIA)[0-9A-Z]{16}'
  'AIza[0-9A-Za-z_-]{35}'
  'gh[pousr]_[A-Za-z0-9]{36,}'
  'xox[baprs]-[A-Za-z0-9-]{10,}'
  'sk-(ant-)?[A-Za-z0-9_-]{24,}'
  '(secret_|ntn_)[A-Za-z0-9]{40,}'
  'ATATT[A-Za-z0-9_=-]{20,}'
  '[a-z][a-z0-9+.-]*://[^/[:space:]:@]+:[^/[:space:]:@${}<>]{4,}@'
  '(password|passwd|secret|token|api[_-]?key)["'"'"' ]*[:=]["'"'"' ]*[A-Za-z0-9+/_!@#%^&*-]{12,}'
)

while IFS= read -r -d '' f; do
  # 1) 올리면 안 되는 파일
  case "$f" in
    *.example) ;;
    data/*|sources.yml|*.sqlite|*.sqlite3|*.db|.env|.env.*|*.pem|*.p8|*.p12|*.jks|*.keystore|*.key|*_rsa)
      echo "막음: 올리면 안 되는 파일 — $f"
      fail=1
      continue
      ;;
  esac

  # 2) 비밀값처럼 생긴 글 (이 스크립트 자신은 뺀다)
  [ "$f" = "$SELF" ] && continue
  content=$(git show ":$f" 2>/dev/null | LC_ALL=C grep -v 'secret-check:allow' || true)
  [ -z "$content" ] && continue
  for i in "${!patterns[@]}"; do
    lines=$(printf '%s\n' "$content" | LC_ALL=C grep -nEi -e "${patterns[$i]}" | cut -d: -f1 | tr '\n' ' ' || true)
    if [ -n "$lines" ]; then
      echo "막음: ${names[$i]} — $f (줄 ${lines% })"
      fail=1
    fi
  done
done < <(git diff --cached --name-only --diff-filter=ACMR -z)

if [ "$fail" -ne 0 ]; then
  echo
  echo "커밋을 멈췄다. 위 항목을 지우거나, 잘못 걸린 줄에 secret-check:allow 를 적는다."
  exit 1
fi
