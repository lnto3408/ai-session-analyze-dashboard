# Gemini CLI Dashboard - Implementation Guide

> Claude Code Dashboard의 디자인과 구조를 기반으로, Gemini CLI 세션 데이터를 분석하고 시각화하는 대시보드를 구축하기 위한 상세 가이드.

---

## 1. 목표

Claude Code용으로 만들어진 세션 분석 대시보드와 동일한 UX/디자인을 Gemini CLI용으로 구현한다.

**최종 산출물:**
- `~/.gemini/dashboard/analyze-sessions.py` — 세션 데이터 수집/분석 스크립트
- `~/.gemini/dashboard/index.html` — 단일 파일 대시보드 (외부 의존성 없음)
- `~/.gemini/dashboard/serve.sh` — 분석 실행 + 로컬 서버 기동

---

## 2. Gemini CLI 데이터 구조

### 2.1 디렉토리 레이아웃

```
~/.gemini/
├── tmp/{projectName}/
│   ├── chats/
│   │   └── session-{DATE}T{TIME}-{UUID}.json   ← 핵심 세션 파일
│   └── logs.json                                ← 간략 메시지 로그
├── history/{projectName}/                       ← 프로젝트별 히스토리
├── antigravity/
│   ├── conversations/*.pb                       ← Protobuf (무시해도 됨)
│   └── mcp_config.json                          ← MCP 설정
├── projects.json                                ← 프로젝트 매핑
├── settings.json                                ← 설정
└── state.json                                   ← 상태
```

### 2.2 세션 JSON 구조 (`chats/session-*.json`)

```json
{
  "sessionId": "9130a424-2439-402a-8f1d-93ec8e5d6de7",
  "projectHash": "sha256hash",
  "startTime": "2026-03-20T05:57:00.000Z",
  "lastUpdated": "2026-03-20T06:30:00.000Z",
  "kind": "main",
  "messages": [
    {
      "id": "uuid",
      "timestamp": "2026-03-20T05:58:30.849Z",
      "type": "user",
      "content": [{"type": "text", "text": "사용자 입력"}]
    },
    {
      "id": "uuid",
      "timestamp": "2026-03-20T05:58:35.000Z",
      "type": "gemini",
      "content": "응답 텍스트",
      "model": "gemini-3-pro-preview",
      "tokens": {
        "input": 8214,
        "output": 14,
        "cached": 0,
        "thoughts": 712,
        "tool": 0,
        "total": 8940
      },
      "thoughts": [
        {"subject": "주제", "description": "사고 과정", "timestamp": "..."}
      ],
      "toolCalls": [
        {
          "id": "call_id",
          "name": "read_file",
          "args": {"path": "/some/file"},
          "result": "...",
          "status": "success",
          "timestamp": "..."
        }
      ]
    },
    {
      "id": "uuid",
      "timestamp": "...",
      "type": "info",
      "content": "시스템 메시지"
    }
  ]
}
```

### 2.3 프로젝트 매핑 (`projects.json`)

```json
{
  "projects": {
    "/Users/agent/gureum": "gureum",
    "/Users/agent/my-app": "my-app"
  }
}
```

### 2.4 Claude Code vs Gemini CLI 데이터 매핑

| 항목 | Claude Code | Gemini CLI |
|------|-------------|------------|
| 세션 저장 위치 | `~/.claude/projects/{encoded-path}/*.jsonl` | `~/.gemini/tmp/{projectName}/chats/*.json` |
| 세션 형식 | JSONL (한 줄에 한 메시지) | JSON (단일 파일에 messages 배열) |
| 메시지 타입 | `user`, `assistant` | `user`, `gemini`, `info` |
| 토큰 필드 | `input_tokens`, `output_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens` | `input`, `output`, `cached`, `thoughts`, `tool`, `total` |
| 모델 필드 | `message.model` | `message.model` |
| 도구 호출 | `content[].type=="tool_use"` 블록 | `message.toolCalls[]` 배열 |
| 프로젝트 탐지 | 디렉토리명에서 경로 역산 | `projects.json` 매핑 + 디렉토리명 |
| 사고 과정 | 없음 | `message.thoughts[]` 배열 (Gemini 고유) |
| stats-cache | `~/.claude/stats-cache.json` | 없음 (직접 계산 필요) |

---

## 3. analyze-sessions.py 구현 가이드

### 3.1 전체 구조

```python
#!/usr/bin/env python3
"""
Gemini CLI Session Analyzer
- Scans ~/.gemini/tmp/*/chats/*.json for session data
- Aggregates token usage, tool calls, model usage
- Outputs: ~/.gemini/dashboard/session-analysis.json
"""

import json, os, glob, sys, platform
from collections import defaultdict, Counter
from datetime import datetime

GEMINI_DIR = os.path.expanduser("~/.gemini")
OUTPUT_FILE = os.path.join(GEMINI_DIR, "dashboard", "session-analysis.json")
```

### 3.2 프로젝트 탐색

```python
def discover_projects():
    """projects.json + tmp/ 디렉토리에서 프로젝트 탐색."""
    projects = {}

    # 1) projects.json 에서 매핑 로드
    pj = os.path.join(GEMINI_DIR, "projects.json")
    if os.path.isfile(pj):
        with open(pj) as f:
            data = json.load(f)
        for path, name in data.get("projects", {}).items():
            projects[name] = path

    # 2) tmp/ 하위 디렉토리에서 추가 탐색
    tmp_dir = os.path.join(GEMINI_DIR, "tmp")
    if os.path.isdir(tmp_dir):
        for entry in os.listdir(tmp_dir):
            if entry == "bin":
                continue
            full = os.path.join(tmp_dir, entry)
            if os.path.isdir(full) and entry not in projects:
                projects[entry] = ""  # 경로 불명, 이름만 존재

    return projects
```

### 3.3 세션 파일 분석

Claude Code의 JSONL과 달리, Gemini는 단일 JSON 파일 구조:

```python
def analyze_session_file(filepath, project_name):
    """단일 세션 JSON 파일에서 토큰, 도구, 메시지 정보 추출."""
    with open(filepath) as f:
        data = json.load(f)

    session = {
        "project": project_name,
        "session_id": data.get("sessionId", os.path.basename(filepath)),
        "file_size_mb": round(os.path.getsize(filepath) / (1024*1024), 2),
        "tokens": {"input": 0, "output": 0, "cached": 0, "thoughts": 0, "tool": 0, "total": 0},
        "models": defaultdict(lambda: {"input":0,"output":0,"cached":0,"thoughts":0,"tool":0,"total":0}),
        "tool_calls": defaultdict(int),    # tool_name -> count
        "tool_types": {"builtin": 0, "mcp": 0},
        "hourly_tokens": defaultdict(lambda: {"input":0,"output":0,"total":0}),
        "daily_hourly_tokens": defaultdict(lambda: {"input":0,"output":0,"total":0}),
        "message_count": 0,
        "user_messages": 0,
        "gemini_messages": 0,
        "first_timestamp": data.get("startTime"),
        "last_timestamp": data.get("lastUpdated"),
        "duration_minutes": 0,
        "first_prompt": "",
        "thought_count": 0,
    }

    for msg in data.get("messages", []):
        msg_type = msg.get("type", "")
        timestamp = msg.get("timestamp", "")
        session["message_count"] += 1

        if msg_type == "user":
            session["user_messages"] += 1
            if not session["first_prompt"]:
                content = msg.get("content", [])
                if isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict) and block.get("text"):
                            session["first_prompt"] = block["text"][:120]
                            break
                elif isinstance(content, str):
                    session["first_prompt"] = content[:120]

        elif msg_type == "gemini":
            session["gemini_messages"] += 1
            tokens = msg.get("tokens", {})
            model = msg.get("model", "unknown")

            for k in ["input", "output", "cached", "thoughts", "tool", "total"]:
                v = tokens.get(k, 0)
                session["tokens"][k] += v
                session["models"][model][k] += v

            # 시간대별 집계
            if timestamp:
                try:
                    ts = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
                    h = str(ts.hour)
                    session["hourly_tokens"][h]["input"] += tokens.get("input", 0)
                    session["hourly_tokens"][h]["output"] += tokens.get("output", 0)
                    session["hourly_tokens"][h]["total"] += tokens.get("total", 0)
                    dh = ts.strftime("%Y-%m-%d %H")
                    session["daily_hourly_tokens"][dh]["input"] += tokens.get("input", 0)
                    session["daily_hourly_tokens"][dh]["output"] += tokens.get("output", 0)
                    session["daily_hourly_tokens"][dh]["total"] += tokens.get("total", 0)
                except:
                    pass

            # 도구 호출 집계
            for tc in msg.get("toolCalls", []):
                name = tc.get("name", "unknown")
                session["tool_calls"][name] += 1
                # MCP 도구 판별 (Gemini에서 MCP 도구명 규칙 확인 필요)
                if name.startswith("mcp_") or name.startswith("mcp__"):
                    session["tool_types"]["mcp"] += 1
                else:
                    session["tool_types"]["builtin"] += 1

            # 사고 과정 카운트
            session["thought_count"] += len(msg.get("thoughts", []))

    # 소요 시간 계산
    if session["first_timestamp"] and session["last_timestamp"]:
        try:
            t1 = datetime.fromisoformat(session["first_timestamp"].replace("Z","+00:00"))
            t2 = datetime.fromisoformat(session["last_timestamp"].replace("Z","+00:00"))
            session["duration_minutes"] = round((t2-t1).total_seconds()/60, 1)
        except:
            pass

    # defaultdict -> dict 변환
    session["models"] = {k: dict(v) for k,v in session["models"].items()}
    session["tool_calls"] = dict(session["tool_calls"])
    session["hourly_tokens"] = {k: dict(v) for k,v in session["hourly_tokens"].items()}
    session["daily_hourly_tokens"] = {k: dict(v) for k,v in session["daily_hourly_tokens"].items()}

    return session
```

### 3.4 메인 실행 흐름

```python
def main():
    projects = discover_projects()
    all_sessions = []
    project_summaries = {}

    # 세션 파일 스캔
    tmp_dir = os.path.join(GEMINI_DIR, "tmp")
    for proj_name in projects:
        chats_dir = os.path.join(tmp_dir, proj_name, "chats")
        if not os.path.isdir(chats_dir):
            continue
        session_files = glob.glob(os.path.join(chats_dir, "session-*.json"))
        for sf in sorted(session_files, key=os.path.getmtime, reverse=True):
            sd = analyze_session_file(sf, proj_name)
            all_sessions.append(sd)

    # 프로젝트별 집계 (Claude Code 구조와 동일)
    # ... (아래 출력 JSON 구조 참고)

    # JSON 출력
    output = {
        "generated_at": datetime.now().isoformat(),
        "projects": project_summaries,
        "sessions": all_sessions,
        "summary": { ... }
    }
    with open(OUTPUT_FILE, "w") as f:
        json.dump(output, f, indent=2, default=str)
```

### 3.5 출력 JSON 구조 (index.html이 소비하는 형태)

대시보드 HTML이 정상 동작하려면 아래 구조를 **정확히** 맞춰야 한다:

```json
{
  "generated_at": "2026-03-30T00:00:00",
  "projects": {
    "project-name": {
      "name": "project-name",
      "session_count": 5,
      "total_tokens": {
        "input": 10000,
        "output": 5000,
        "cached": 2000,       // Claude: cache_read
        "thoughts": 3000,     // Gemini 고유
        "tool": 500,          // Gemini 고유
        "total": 20500
      },
      "total_tool_calls": {"read_file": 10, "write_file": 5},
      "total_tool_types": {"builtin": 12, "mcp": 3},
      "total_messages": 100,
      "total_user_messages": 50,
      "total_file_size_mb": 2.5,
      "models": {
        "gemini-3-pro-preview": {"input": 10000, "output": 5000, ...}
      },
      "sessions": ["session-id-1", "session-id-2"]
    }
  },
  "sessions": [
    {
      "project": "project-name",
      "session_id": "uuid",
      "file_size_mb": 0.5,
      "tokens": {"input": 2000, "output": 1000, "cached": 500, "thoughts": 300, "tool": 0, "total": 3800},
      "models": {...},
      "tool_calls": {"read_file": 3},
      "tool_types": {"builtin": 3, "mcp": 0},
      "hourly_tokens": {"14": {"input": 1000, "output": 500, "total": 1500}},
      "daily_hourly_tokens": {"2026-03-29 14": {"input": 1000, "output": 500, "total": 1500}},
      "message_count": 20,
      "user_messages": 10,
      "gemini_messages": 10,
      "first_timestamp": "2026-03-29T14:00:00Z",
      "last_timestamp": "2026-03-29T15:30:00Z",
      "duration_minutes": 90,
      "first_prompt": "첫 번째 사용자 입력...",
      "thought_count": 15
    }
  ],
  "stats_cache": {},
  "summary": {
    "total_projects": 3,
    "total_sessions": 10,
    "total_tokens": {"input": 50000, "output": 25000, "cached": 10000, "thoughts": 15000, "tool": 2000, "total": 102000},
    "grand_total_tokens": 102000,
    "hourly_tokens": {
      "0": {"input": 100, "output": 50, "total": 150},
      "1": {"input": 0, "output": 0, "total": 0},
      ...
      "23": {"input": 200, "output": 100, "total": 300}
    },
    "daily_hourly_tokens": {
      "2026-03-28 00": {"input": 100, "output": 50, "total": 150},
      ...
    }
  }
}
```

---

## 4. index.html 디자인 가이드

### 4.1 디자인 시스템

단일 HTML 파일, 외부 라이브러리 없음. CSS 변수 기반 다크 테마:

```css
:root {
  --bg: #0a0a0f;      /* 배경 */
  --s1: #12121a;      /* 패널 배경 */
  --s2: #1a1a26;      /* 내부 요소 배경 */
  --s3: #22222f;      /* 호버 배경 */
  --bd: #2a2a3a;      /* 테두리 */
  --tx: #e4e4ef;      /* 텍스트 */
  --dim: #8888a0;     /* 보조 텍스트 */
  --ac: #7c6aef;      /* 메인 액센트 (보라) */
  --ac2: #4ecdc4;     /* 서브 액센트 (민트) */
  --ac3: #ff6b6b;     /* 경고/output (빨강) */
  --ac4: #ffd93d;     /* 하이라이트 (노랑) */
  --ac5: #6bcb77;     /* 성공 (초록) */
}
```

> Gemini 브랜딩에 맞게 메인 액센트 컬러를 `#4285f4` (Google Blue) 또는 `#8ab4f8`로 변경하는 것을 권장.

### 4.2 레이아웃 구조

```
+--sidebar(240px)---+--main(flex:1)----------------------------+
| Dashboard Title   | [Overview] [Project] [Tokens] [Tools]    |
| ─────────────     | ──────────────────────────────────────── |
| PROJECTS          | KPI Cards (6개 그리드)                     |
|  * All Projects   | ──────────────────────────────────────── |
|  * project-a      | 2-column grid: Daily Charts              |
|  * project-b      | ──────────────────────────────────────── |
|  * ...            | 3-column grid: Bar Charts + Donut        |
|                   | ──────────────────────────────────────── |
| ─────────────     | Hourly Heatmap                           |
| stats summary     |                                          |
+-------------------+------------------------------------------+
```

### 4.3 핵심 컴포넌트

#### KPI 카드
```html
<div class="kpi">  <!-- grid: repeat(auto-fit, minmax(130px, 1fr)) -->
  <div class="k">
    <div class="l">LABEL</div>      <!-- 9px uppercase -->
    <div class="v m">VALUE</div>    <!-- 20px bold mono -->
    <div class="s">subtitle</div>   <!-- 9px dim -->
  </div>
</div>
```

#### 바 차트
```html
<div class="bc">  <!-- flex column gap:5px -->
  <div class="br">  <!-- flex row -->
    <div class="bl m">label</div>        <!-- 95px right-aligned -->
    <div class="bt"><div class="bf" style="width:60%;background:#7c6aef"></div></div>
    <div class="bv m">value</div>        <!-- 50px right-aligned -->
  </div>
</div>
```

#### 도넛 차트
SVG로 구현, `stroke-dasharray`와 `stroke-dashoffset`으로 세그먼트 표현:
```javascript
function donut(el, entries, total) {
  const r=42, ci=2*Math.PI*r;
  let offset=0;
  // 각 entry: [label, count, color]
  // SVG circle로 각 세그먼트 렌더링
}
```

#### 일별 바 차트
```html
<div class="dc" style="height:90px">  <!-- flex, align-items:flex-end -->
  <div class="db">  <!-- flex column, justify:flex-end -->
    <div class="dbar" style="height:60%;background:var(--ac)" data-t="tooltip text"></div>
    <div class="dlbl">03-29</div>
  </div>
</div>
```

#### 히트맵 (24시간)
```html
<div class="hm">  <!-- grid: repeat(24, 1fr) -->
  <div class="hc" style="background:rgba(124,106,239,0.5)" data-t="14:00 - 150"></div>
</div>
```

### 4.4 탭 구조

| 탭 | 내용 |
|----|------|
| **Overview** | KPI 6개 + Daily Tokens 차트 + Daily Activity 차트 + Projects by Tokens 바차트 + Top Tools 바차트 + Token Distribution 도넛 + Hourly Heatmap |
| **Project** | 선택된 프로젝트의 KPI + Token Breakdown 바 + File Tree + Memory + Tools 바차트 + Sessions 리스트 |
| **Tokens** | Token KPI + Tokens by Project 바차트 + Output by Project 바차트 + Hourly Token Usage (시간대별) + Daily-Hourly Timeline (최근 7일) + Cache Efficiency 바차트 + Top Sessions 리스트 |
| **Tools** | Tool KPI + Built-in 바차트 + MCP 바차트 + Types 도넛 |

### 4.5 Gemini 고유 확장 포인트

Claude Code에 없는 Gemini 고유 데이터를 활용한 추가 시각화:

1. **Thoughts 분석** (Overview 또는 별도 탭)
   - 세션당 평균 thought 수
   - thought 토큰 비율 (전체 대비)
   - thought subject 빈도 차트

2. **토큰 분류 확장**
   - Claude: input / output / cache_read / cache_creation (4종)
   - Gemini: input / output / cached / thoughts / tool (5종)
   - 도넛 차트에 5개 세그먼트 반영

3. **모델별 비교**
   - Gemini는 여러 모델 (gemini-3-pro, gemini-3-flash 등) 사용 가능
   - 모델별 토큰 사용량 비교 차트

---

## 5. serve.sh

```bash
#!/bin/bash
PORT=${1:-9900}
DIR="$HOME/.gemini/dashboard"

echo ""
echo "  Gemini CLI Dashboard"
echo "  ===================="
echo ""
echo "  [1/1] Analyzing sessions..."
python3 "$DIR/analyze-sessions.py"
echo ""
echo "  Dashboard: http://localhost:${PORT}"
echo "  Press Ctrl+C to stop."
echo ""
cd "$DIR" && python3 -m http.server "$PORT"
```

---

## 6. 토큰 타입 매핑 (HTML 수정 시 주의)

Claude Code 대시보드 HTML의 토큰 색상 매핑:

```javascript
// Claude Code 원본
const TC = {
  input: '#7c6aef',        // 보라
  output: '#ff6b6b',       // 빨강
  cache_read: '#4ecdc4',   // 민트
  cache_creation: '#ffd93d' // 노랑
};

// Gemini CLI 용으로 변경
const TC = {
  input: '#4285f4',     // Google Blue
  output: '#ea4335',    // Google Red
  cached: '#34a853',    // Google Green
  thoughts: '#fbbc04',  // Google Yellow
  tool: '#9aa0a6'       // Gray
};
```

HTML 내에서 `cache_read`, `cache_creation` 키를 참조하는 모든 곳을 `cached`, `thoughts`, `tool`로 변경해야 한다.

**변경이 필요한 JS 함수들:**
- `pt(p)` — 프로젝트 총 토큰 계산
- `st(s)` — 세션 총 토큰 계산
- `rOverview()` — KPI, 도넛 차트
- `rProject()` — 프로젝트 상세 토큰 바
- `rTokens()` — Tokens 탭 전체
- `rTools()` — 도구 타입 집계

---

## 7. 구현 순서 (권장)

1. **`analyze-sessions.py`** 먼저 완성
   - `~/.gemini/tmp/*/chats/session-*.json` 스캔
   - 위 3.5절의 JSON 구조로 출력
   - 실행하여 `session-analysis.json` 생성 확인

2. **`index.html`** Claude Code 버전을 복사 후 수정
   - 타이틀: "Gemini CLI Dashboard"
   - 토큰 키 매핑 변경 (cache_read → cached, cache_creation → thoughts 등)
   - `pt()`, `st()` 함수에서 토큰 합산 키 변경
   - 액센트 컬러 변경 (선택)
   - Thoughts 관련 KPI/차트 추가 (선택)

3. **`serve.sh`** 작성 후 통합 테스트

4. **검증**
   - `python3 analyze-sessions.py` 에러 없이 완료
   - `session-analysis.json` 생성 확인
   - 브라우저에서 대시보드 정상 렌더링 확인
   - 각 탭 (Overview, Project, Tokens, Tools) 데이터 표시 확인

---

## 8. 참고: Claude Code 원본 파일

이 가이드와 함께 아래 원본 파일을 참고로 전달할 것:
- `~/.claude/dashboard/analyze-sessions.py` (v3, 범용화 완료)
- `~/.claude/dashboard/index.html` (단일 파일 대시보드)
- `~/.claude/dashboard/serve.sh` (서버 스크립트)

원본 파일의 전체 구조와 패턴을 유지하되, 데이터 소스와 토큰 필드명만 Gemini에 맞게 변경하면 된다.
