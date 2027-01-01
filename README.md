# level-up-together-developer-RAG

Level Up Together 개발 문서를 찾아 주는 검색 도구다.

RAG 은 "질문이 오면 관련 문서를 먼저 찾고, 그 내용을 근거로 답하게 하는 방식"이다.
이 도구는 그중 "찾는" 부분을 맡는다. 답은 Claude Code 가 만든다.

> **지금 상태 (2027-01-01)**: 레포 문서를 Confluence 에 복사하는 도구와, Confluence 를 찾는 검색 도구(낱말 색인 + 뜻 색인 + MCP 서버)가 있다. 아래 "검색 도구"를 본다.

## 왜 만드나

Level Up Together 는 두 사람이 만드는 서비스다. 코드 레포가 10개쯤이고, 문서가 세 군데에 있었다.

| 문서가 있던 곳 (2026-12-27) | 양 |
| --- | --- |
| git 레포의 문서 (`docs/`, `CLAUDE.md`, `README.md`) | 292개, 3.3MB |
| Notion | 약 170쪽 |
| Confluence | 86개 |

문서를 찾을 때 다섯 가지가 걸렸다.

1. **흩어져 있다.** 같은 주제가 레포, Notion, Confluence 에 나뉘어 있다.
2. **받아 두지 않은 레포의 문서는 볼 수 없다.** 개발자가 모든 레포를 자기 컴퓨터에 받아 두지 않는다.
3. **옛 문서가 지금 문서와 충돌한다.** 옛 문서는 알림이 25종이라고 적는다. 지금 코드는 42종이다. 그대로 검색하면 옛 답이 나온다.
4. **같은 글이 두 곳에 있다.**
5. **낱말이 정확히 맞아야 하는 질문이 많다.** 티켓 번호, 오류 코드, 클래스 이름 같은 것이다. 뜻으로만 찾는 검색은 이런 것을 잘 놓친다.

## 어떻게 푸나

먼저 모두가 보는 곳을 Confluence 하나로 모은다. 그다음 Confluence 를 검색한다.

```mermaid
flowchart LR
  A[git 레포 문서<br/>원본] -->|비밀값 검사 후<br/>자동 복사| C[Confluence<br/>모두가 보는 곳]
  B[함께 쓰는 문서<br/>원본] --> C
  C --> D[내려받기]
  D --> E[비밀값 검사]
  E --> F[제목 단위로 자르기]
  F --> G[(색인<br/>낱말 + 뜻)]
  G --> H[검색 도구]
  H --> I[Claude Code]
```

1. 레포 문서를 Confluence 에 복사한다. 문서가 바뀐 push 때 자동으로 돈다. 원본은 레포에 둔다. 복사본에는 "원본은 레포다"라고 적는다.
2. Confluence 의 문서를 마크다운으로 내려받는다. 파일 머리에 출처, 마지막 수정일, 상태를 적는다.
3. 비밀값처럼 생긴 글이 있는 문서는 넣지 않는다.
4. 제목 단위로 자른다. 조각 앞에 경로를 붙인다. 예: `product-service › CLAUDE.md › 구독 › 결제 안내`
5. 낱말 검색과 뜻 검색을 함께 쓴다. "지금 문서"를 위로 올린다.
6. Claude Code 가 부를 수 있는 도구(MCP 서버)로 내준다.

## 정한 것과 이유

| 정한 것 | 이유 |
| --- | --- |
| 모두가 보는 곳은 Confluence 하나다 | 레포를 받아 두지 않아도 읽는다. 검색 결과의 링크를 모두가 열 수 있다 |
| 레포 문서는 옮기지 않고 복사한다 | Claude Code 가 레포의 `CLAUDE.md` 를 읽는다. 문서가 코드와 같은 커밋에서 바뀐다 |
| 복사는 문서가 바뀐 push 때 자동으로 돈다 | 사람이 돌리지 않아도 된다. 건너뛴 push 는 하루에 한 번 도는 작업이 따라잡는다 |
| 개인 기록은 각자의 Notion 에 둔다 | 함께 보는 문서와 섞지 않는다. 검색에 넣지 않는다 |
| 검색 도구는 Confluence 만 읽는다 | 읽을 곳이 하나다. 필요한 토큰도 하나다 |
| 색인은 전부 내 컴퓨터에서 만든다 | 내부 문서를 또 다른 회사로 보내지 않는다. 양이 작아서 이것으로 충분하다 |
| 저장은 SQLite 파일 하나 | 조각이 약 3천 개다. 전용 벡터 DB 가 필요 없다 |
| 낱말 검색은 3글자 단위 색인 | 한국어와 `LUT-1025` 같은 식별자가 그대로 걸린다 |
| 뜻 검색은 내려받아 돌리는 공개 임베딩 모델 | 외부 API 에 문서를 보내지 않는다 |
| 복사본은 손으로 고치지 않는다 | 원본은 한 곳뿐이다. Confluence 의 레포 복사본과 내 컴퓨터의 복사본은 자동으로만 만든다 |
| 문서마다 상태를 붙인다 (지금 문서 / 그때 기록 / 보관) | 옛 문서가 답으로 나오는 것을 막는다 |
| 시험 질문으로 채점한다 | 고칠 때마다 좋아졌는지 숫자로 본다 |

처음에는 세 군데에서 각각 내려받도록 설계했다. 2026-12-28 에 위처럼 바꿨다. 바꾼 이유, 복사 규칙, 다른 선택지와 비용 비교는 [`docs/design.md`](docs/design.md) 에 있다.

## 이 레포에 넣는 것과 넣지 않는 것

이 레포는 공개다. 도구만 넣는다. 문서 자체는 넣지 않는다.

| 넣는 것 | 넣지 않는 것 |
| --- | --- |
| 레포 문서를 Confluence 에 복사하는 코드 | 내려받은 문서 복사본 |
| 내려받기, 자르기, 색인, 검색 코드 | 색인 파일과 임베딩 값 |
| 검색 도구(MCP 서버) | 내부 주소와 공간 이름 |
| 채점 도구 | 실제 설정 파일 |
| 예시 설정 파일 (`sources.example.yml`) | 내부 문서로 만든 시험 질문 |
| 설계 설명과 결과 숫자 | API 토큰과 비밀번호 |

넣지 않는 것은 `data/` 폴더와 `sources.yml` 에 둔다. 둘 다 `.gitignore` 로 막혀 있다.

## 비밀값을 막는 장치

레포를 받은 뒤 한 번 실행한다.

```bash
git config core.hooksPath .githooks
```

그러면 커밋할 때마다 `scripts/check-secrets.sh` 가 돈다. 아래에 걸리면 커밋을 막는다.

- 올리면 안 되는 파일: `data/` 아래, `sources.yml`, 색인 파일, 키 파일
- 비밀값처럼 생긴 글: 개인 키, API 키, 토큰, 주소 안의 비밀번호

검사에서 빼야 하는 줄에는 `secret-check:allow` 를 적는다.

## 레포 문서 복사

`scripts/mirror` 가 레포 문서를 Confluence 에 복사한다. 파이썬 3 만 있으면 된다. 따로 깔 것이 없다.

| 명령 | 하는 일 |
| --- | --- |
| `scripts/mirror` | 계획만 본다. 네트워크를 쓰지 않는다 |
| `scripts/mirror --remote` | Confluence 와 견줘 무엇이 바뀔지 본다. 읽기만 한다 |
| `scripts/mirror --apply` | 올린다 |
| `scripts/mirror --apply --prune` | 올리고, 레포에서 사라진 문서의 복사본을 휴지통으로 보낸다 |

- `--fetch` 를 붙이면 읽기 전에 `git fetch` 를 한다.
- `--repo <이름>`, `--only <파일 모양>`, `--limit <수>` 를 붙이면 일부만 올린다. 처음 시험할 때 쓴다.
- `--preview <폴더>` 를 붙이면 만든 쪽을 파일로 쓴다. 올리기 전에 눈으로 볼 때 쓴다.
- `--quiet` 를 붙이면 쪽 제목과 계정 이름을 찍지 않고 수만 찍는다.
- `--repos-dir <폴더> --clone` 을 붙이면 레포를 그 폴더 아래로 GitHub 에서 받는다. 문서 경로만 받는다. 토큰은 `LUTRAG_GITHUB_TOKEN` 환경 변수로 준다.

종료 코드: `0` 정상 · `1` 실패한 쪽이나 읽지 못한 레포가 있음 · `2` 설정 오류 · `3` 비밀값 검사에 걸린 문서가 있음(그 문서만 빼고 올렸다).

### 자동 실행

`.github/workflows/mirror-docs.yml` 이 복사한다. 세 가지 때에 돈다.

| 때 | 어떻게 |
| --- | --- |
| 레포 main 에 문서가 바뀐 push | 그 레포의 `.github/workflows/docs-to-confluence.yml` 이 이 작업을 부른다 |
| 하루 한 번 (UTC 19:23) | 예약 실행. `[skip ci]` 커밋이나 부르기 실패로 빠진 것을 따라잡는 안전망이다 |
| 손으로 | Actions 화면이나 `gh workflow run mirror-docs.yml` |

- 처음에는 매시간 예약 실행만 두었다. GitHub 의 예약 실행은 제시간에 돈다는 약속이 없다. 2026-12-31 에 매시 실행 10번 중 1번만 돌았다. 이 조직의 매일 자정 작업은 지난 51일 동안 가운데 값으로 6시간 늦게 돌았다. 그래서 push 로 부르는 것을 주로 쓴다.
- 부르는 작업 파일의 원본은 이 레포의 `ci/docs-to-confluence.yml` 이다. 복사할 레포를 더하면 그 레포에도 이 파일과 비밀값 `RAG_DISPATCH_TOKEN` 을 넣는다.
- `RAG_DISPATCH_TOKEN` 은 이 레포 하나에만 "Actions 읽기·쓰기"가 되는 fine-grained 토큰이다. 그 토큰으로는 복사 작업을 부르는 것 말고 다른 레포에 아무것도 할 수 없다.
- 부르는 작업은 비공개 레포의 Actions 시간을 쓴다. 한 번에 1분으로 센다(실제로는 10초쯤).

- 이 레포는 공개라 Actions 사용 시간이 들지 않는다.
- 비공개 레포 이름과 Confluence 주소·폴더 번호는 작업 파일에 적지 않는다. 비밀값 `MIRROR_CONFIG`(설정 파일 내용)에서 읽는다.
- 실행 기록도 공개라서 `--quiet` 로 수만 찍는다.
- 사라진 문서의 복사본은 `--prune` 으로 휴지통에 보낸다. 레포를 하나라도 읽지 못하면 치우지 않는다.

필요한 비밀값

| 이름 | 내용 |
| --- | --- |
| `MIRROR_CONFIG` | `sources.yml` 의 `confluence`·`mirror` 부분. 레포마다 `github: <org>/<repo>` 가 있어야 한다 |
| `CONFLUENCE_EMAIL` | Atlassian 로그인 이메일 |
| `CONFLUENCE_TOKEN` | Atlassian API 토큰 (범위 없는 토큰) |
| `LUTRAG_GITHUB_TOKEN` | 문서를 읽을 레포들의 Contents 읽기만 되는 GitHub 토큰 (fine-grained) |

실행이 실패하면 GitHub 가 알림 메일을 보낸다. 어느 문서가 문제인지는 내 컴퓨터에서 `scripts/mirror --remote` 로 본다.

### 준비

1. `sources.example.yml` 을 `sources.yml` 로 복사해서 고친다. `sources.yml` 은 git 에 올리지 않는다.
2. Confluence 에 레포마다 폴더를 만든다. 폴더 주소 끝의 숫자를 `folder_id` 에 적는다.
3. Atlassian API 토큰을 만든다. 환경 변수 `CONFLUENCE_EMAIL` 과 `CONFLUENCE_TOKEN` 으로 준다.

macOS 에서는 토큰을 키체인에 넣어 두면 `scripts/mirror` 가 읽는다. zsh 에서 아래 한 줄을 실행한다.

```bash
read -rs "T?토큰 붙여넣기: "; echo; security add-generic-password -U -s lutrag-confluence -a "<Atlassian 이메일>" -w "$T"; echo "넣은 길이: ${#T}"; unset T
```

- 토큰을 명령 줄에 적지 않는다. 명령 기록에는 `$T` 로만 남는다.
- `security ... -w` 가 직접 묻게 하지 않는다. 그 입력 칸은 128자에서 잘라서, 그보다 긴 Atlassian 토큰이 잘린 채 들어간다(2026-12-31 에 겪음 — 거절 응답은 401·403).
- 토큰은 "범위가 없는" API 토큰을 만든다. 범위가 있는 토큰은 사이트 주소(`<site>.atlassian.net`)로 받아 주지 않는다.

### 복사하는 방식

| 규칙 | 내용 |
| --- | --- |
| 읽는 곳 | 작업 폴더가 아니라 기준 브랜치(`origin/<branch>`)의 내용을 읽는다 |
| 쪽 제목 | `<레포> › <파일 경로>` 다. 쪽을 이 제목으로 찾는다 |
| 머리 안내 | 쪽 맨 위에 "원본은 레포에 있다"와 원본 경로, 커밋, 복사한 때, 지문을 적는다 |
| 바뀐 것만 | 쪽 내용의 지문(해시)이 전과 같으면 올리지 않는다 |
| 긴 문서 | `split_over_kb` 를 넘으면 제목마다 쪽을 나눈다. 맨 위 쪽에 나눈 쪽의 차례를 적는다 |
| 링크 | 함께 올리는 문서로 가는 링크는 Confluence 쪽으로 보낸다. 그 밖의 파일은 GitHub 로 보낸다 |
| 비밀값 | 걸린 문서는 올리지 않는다. 걸린 글은 보여 주지 않고 줄 번호와 종류만 보여 준다 |
| 라벨 | `repo-mirror` 와 `extra_labels` 에 적은 라벨을 붙인다 |

마크다운을 Confluence 형식으로 바꾸는 코드는 `src/lutrag/md2storage.py` 에 있다. 체크 상자는 누를 수 없는 표시(☑, ☐)로 바꾼다. 복사본에서 누르면 원본과 달라지기 때문이다.

### 검사

```bash
PYTHONPATH=src python3 -m unittest discover -s tests
```

임시 git 저장소와 가짜 Confluence 로 처음부터 끝까지 돌려 본다. 네트워크를 쓰지 않는다.

## 검색 도구

Confluence 의 쪽을 내 컴퓨터에 내려받아 색인을 만들고 찾는다. 문서와 색인은 밖으로 나가지 않는다.

### 준비

1. `sources.example.yml` 을 `sources.yml` 로 복사한다. `confluence:` 부분만 고치면 된다. `mirror:` 부분은 없어도 된다.
2. Atlassian API 토큰을 넣는다. 넣는 법은 위 "레포 문서 복사 > 준비"와 같다(키체인 항목 `lutrag-confluence`).

### 명령

```bash
scripts/rag update              # 바뀐 쪽만 내려받고 색인을 다시 만든다 (fetch + index)
scripts/rag search "질문"        # 찾는다. --all 을 붙이면 보관 문서도 찾는다
scripts/rag eval -v             # 시험 질문으로 채점한다
scripts/rag serve               # Claude Code 가 부르는 검색 도구(MCP 서버)로 뜬다
```

| 단계 | 하는 일 |
| --- | --- |
| 내려받기 (`fetch`) | 공간의 쪽을 `data/pages/<쪽 번호>.md` 로 받는다. 쪽 버전이 같으면 다시 받지 않는다. Confluence 에서 사라진 쪽은 지운다 |
| 비밀값 검사 | 받을 때마다 한다. 걸린 쪽은 파일로 두지 않는다. 색인을 만들 때도 한 번 더 본다 |
| 상태 | 라벨로 정한다. `doc-archived` = 보관(기본 검색에서 뺀다), `doc-current` = 지금 문서(점수를 조금 올린다), 그 밖 = 그때 기록 |
| 자르기 (`index`) | 제목마다 자른다. 1500자가 넘으면 빈 줄에서 더 자른다. 코드 블록 가운데서는 자르지 않는다 |
| 낱말 색인 | SQLite 전문 검색(FTS5)의 BM25 점수. 한글은 2글자씩, 영문 이름은 쪼갠 것까지 넣는다 (`src/lutrag/search.py`) |
| 뜻 색인 | 조각마다 임베딩(글의 뜻을 숫자 목록으로 바꾼 것)을 만든다. 글이 바뀐 조각만 새로 만든다(`data/embeddings.sqlite` 캐시) |
| 합치기 | 두 색인의 순위를 RRF(순위 역수의 합, 1 / (60 + 순위))로 합친다. 뜻 색인이 없으면 낱말 색인만 쓴다 |

### 뜻 색인

임베딩은 내 컴퓨터에서 만든다. 모델은 다국어 임베딩 모델 bge-m3 이고, llama.cpp 의 `llama-server` 로 돌린다.

1. `brew install llama.cpp`
2. 모델 파일(634,553,760 바이트)을 받고 SHA-256 을 대조한다.

```bash
mkdir -p models
curl -L -o models/bge-m3-q8_0.gguf \
  "https://huggingface.co/ggml-org/bge-m3-Q8_0-GGUF/resolve/9eba04c5d75ba5a1595e45de734d36bef4e5cb98/bge-m3-q8_0.gguf"
shasum -a 256 models/bge-m3-q8_0.gguf
# aa473d51f451a22f0fcf39ba3330c14bed38a385712b1113440f69df4047a173 이어야 한다
```

3. `scripts/rag update` 를 돈다. 처음에는 조각 2,900개쯤의 임베딩을 만드느라 3~4분 걸린다(M2 Max). 그 뒤로는 바뀐 조각만 만든다.

- 명령이 돌 때만 `llama-server` 를 띄운다. 이 컴퓨터 안(127.0.0.1)에서만 듣는다. 명령이 끝나면 끈다.
- MCP 서버로 뜰 때는 미리 띄워 두고, MCP 서버가 끝날 때 함께 끈다. 강제로 끝나도 2초 안에 따라 꺼진다.
- 모델 파일은 git 에 올리지 않는다(`models/`).

### Claude Code 에 연결

```bash
claude mcp add --scope user lut-docs -- "$PWD/scripts/rag" serve
```

- 이 레포 폴더에서 한 번 실행한다. 그 뒤로 모든 레포의 Claude Code 에서 `search_docs`, `read_doc`, `find_docs` 도구를 쓸 수 있다.
- 서버는 문서를 내려받지 않는다. 새 문서를 보려면 `scripts/rag update` 를 돈다. 서버는 다시 켜지 않아도 새 색인을 읽는다.

### 시험 질문

실제 질문은 `data/eval/questions.yml` 에 둔다. 내부 문서의 내용이 들어가서 git 에 올리지 않는다. 모양은 `eval/questions.example.yml` 을 본다.

## 폴더

```
README.md
docs/design.md         문서를 두는 곳, 복사 규칙, 선택지 비교와 비용
sources.example.yml    예시 설정
scripts/mirror         레포 문서를 Confluence 에 복사한다
scripts/rag            검색 도구 (update · search · eval · serve)
models/                뜻 색인 모델 파일 (git 에 올리지 않는다)
eval/                  시험 질문 파일의 예시
scripts/check-secrets.sh  커밋 전 비밀값 검사
ci/docs-to-confluence.yml  각 레포에 두는 작업 파일의 원본 (문서가 바뀌면 복사 작업을 부른다)
src/lutrag/            도구 코드
tests/                 자동 검사
.githooks/             커밋 전 검사
data/                  내려받은 쪽(pages/), 색인(index.sqlite), 시험 질문(eval/). git 에 올리지 않는다
```

## 순서

- [ ] 문서에 남은 비밀값 정리 (Confluence 에 올리기 전에)
- [ ] 함께 쓰는 문서를 Confluence 로 모으기
- [x] 레포 문서를 Confluence 에 복사 (비밀값 검사 포함)
- [x] 시험 질문 30개와 채점 도구
- [x] Confluence 에서 내려받기
- [x] 비밀값 검사를 내려받기에 연결
- [x] 제목 단위로 자르기
- [x] 낱말 색인을 만들고 채점
- [x] 뜻 색인을 더하고 채점 결과 비교
- [x] 검색 도구(MCP 서버)
- [x] 바뀐 문서만 다시 복사하고 다시 색인 (복사·내려받기·임베딩 모두 바뀐 것만 한다. 낱말 색인은 1초라 매번 새로 만든다)

## 결과

시험 질문 30개 중 정답 쪽을 상위 5개 쪽 안에서 찾은 비율이다. 2027-01-01, 쪽 249개 · 조각 2,869개로 쟀다.

| 방식 | 전체 | exact (11) | concept (19) | MRR |
| --- | --- | --- | --- | --- |
| 낱말 색인 (처음) | 25/30 (83%) | 10/11 | 15/19 | 0.73 |
| 낱말 색인 (질문의 흔한 말 빼기 + 이름·숫자에 무게) | 26/30 (87%) | 11/11 | 15/19 | 0.75 |
| 뜻 색인만 | 25/30 (83%) | 10/11 | 15/19 | 0.74 |
| **둘을 합침 (지금 쓰는 방식)** | **27/30 (90%)** | 11/11 | 16/19 | **0.82** |

- MRR 은 첫 정답 순위의 역수 평균이다. 정답이 늘 1등이면 1이다.
- 낱말 색인만 쓸 때 못 찾은 4개는 모두 문서와 다른 말로 물은 질문이었다. 예: 질문은 "길드장", 문서는 "길드 마스터".
- 뜻 색인은 그런 질문을 찾지만, 오류 코드·이름은 낱말 색인보다 못 찾는다. 그래서 둘을 합친다. 합치면 둘보다 낫다.
- 합쳐도 못 찾는 3개는 정답이 긴 조각의 한 줄에만 있는 질문이다(예: "길드 레벨 강등"은 캐시 표의 한 칸).

## 한계

- 개발자용이다. 앱 사용자에게 답하는 용도가 아니다.
- 문서의 내용이 맞는지는 판단하지 않는다. 찾아 줄 뿐이다. 문서와 코드가 다르면 코드가 맞다.
- Confluence 에 없는 문서는 찾지 못한다. 각자의 Notion 에 둔 개인 기록이 그렇다.
- 레포 문서는 기준 브랜치 하나의 내용만 찾는다. 작업 중인 브랜치의 문서는 레포에서 본다.
