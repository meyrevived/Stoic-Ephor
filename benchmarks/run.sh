#!/bin/bash
# stoic-ephor benchmark runner (baseline harness)
#
# Fires prompts from prompts.json at EnMaaS models with and without each Ephor
# tier injected as the system message. Arms: vanilla, counsel, ephor, spartan,
# leonidas. Records per-call usage as JSONL under results/baseline-<date>/.
#
# Requirements:
#   - ENMAAS_API_KEY environment variable set
#   - curl, jq, node installed
#
# Usage: bash benchmarks/run.sh [--model KEY] [--cycles N] [--preflight-only] [--date YYYYMMDD]
#   --model KEY        run a single model (default: all enabled models)
#   --cycles N         cycles per model (default: 5)
#   --preflight-only   run one call per enabled model, then exit
#   --date DATE        override baseline date (default: today, YYYYMMDD)
#
# After a run, aggregate it: python3 benchmarks/aggregate.py --run <run-id>

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
PROMPTS_FILE="$SCRIPT_DIR/prompts.json"
MODELS_FILE="$SCRIPT_DIR/models.json"
RESULTS_DIR="$SCRIPT_DIR/results"
BASE_URL="${ENMAAS_BASE_URL:-https://api.enmaas.devshift.net}"
MAX_TOKENS=8192
CYCLES=5
ONLY_MODEL=""
PREFLIGHT_ONLY=0
DATE_OVERRIDE=""

while [ $# -gt 0 ]; do
  case "$1" in
    --model) ONLY_MODEL="$2"; shift 2;;
    --cycles) CYCLES="$2"; shift 2;;
    --preflight-only) PREFLIGHT_ONLY=1; shift;;
    --date) DATE_OVERRIDE="$2"; shift 2;;
    -h|--help) sed -n '2,21p' "$0"; exit 0;;
    *) echo "Unknown arg: $1" >&2; exit 2;;
  esac
done

if [ -z "${ENMAAS_API_KEY:-}" ]; then
  echo "Error: ENMAAS_API_KEY not set" >&2
  exit 1
fi
for bin in curl jq node; do
  command -v "$bin" >/dev/null || { echo "Error: $bin not found" >&2; exit 1; }
done

BENCH_DATE="${DATE_OVERRIDE:-$(date +%Y%m%d)}"
OUT_ROOT="$RESULTS_DIR/baseline-$BENCH_DATE"
mkdir -p "$OUT_ROOT"

# ---- Arms: system text from the real SessionStart hook, verbatim stdout ----
capture_arm() { # tier -> file
  local tier="$1" out="$2" tmp xdg
  tmp="$(mktemp -d)"; xdg="$(mktemp -d)"
  (cd "$tmp" && EPHOR_DEFAULT_TIER="$tier" CLAUDE_CONFIG_DIR="$tmp/cfg" XDG_CONFIG_HOME="$xdg" \
     node "$REPO_ROOT/src/hooks/ephor-activate.js" > "$out")
  rm -rf "$tmp" "$xdg"
}

ARM_DIR="$OUT_ROOT/.arms"
mkdir -p "$ARM_DIR"
printf 'You are a helpful assistant.' > "$ARM_DIR/vanilla.txt"
for tier in counsel ephor spartan leonidas; do
  capture_arm "$tier" "$ARM_DIR/$tier.txt"
done

ARMS=(vanilla counsel ephor spartan leonidas)

# ---- HTTP with retry on 429/5xx/timeouts; other 4xx recorded, not retried ----
http_post() { # url, bodyfile, respfile -> sets HTTP_CODE
  local url="$1" body="$2" out="$3"
  local backoffs=(1 4 16) attempt=0 wait ra
  local headers_file
  headers_file="$(mktemp)"
  while :; do
    HTTP_CODE=$(curl -sS -o "$out" -D "$headers_file" -w '%{http_code}' --max-time 300 \
      -X POST "$url" \
      -H "Authorization: Bearer $ENMAAS_API_KEY" \
      -H "x-api-key: $ENMAAS_API_KEY" \
      -H "anthropic-version: 2023-06-01" \
      -H "Content-Type: application/json" \
      --data-binary "@$body" 2>/dev/null) || HTTP_CODE=000
    case "$HTTP_CODE" in
      200) rm -f "$headers_file"; return 0;;
      429|5[0-9][0-9]|000)
        if [ $attempt -lt 3 ]; then
          wait="${backoffs[$attempt]}"
          ra=$(grep -i '^Retry-After:' "$headers_file" 2>/dev/null | tail -1 | tr -d '\r' | awk '{print $2}')
          if [ -n "$ra" ] && [[ "$ra" =~ ^[0-9]+$ ]]; then wait="$ra"; fi
          sleep "$wait"; attempt=$((attempt + 1)); continue
        fi
        rm -f "$headers_file"; return 0;;
      *) rm -f "$headers_file"; return 0;;
    esac
  done
}

# ---- API dispatch -----------------------------------------------------------
call_model() { # model_json, system_file, prompt, body_file -> response in body_file.resp, code in HTTP_CODE
  local m="$1" system_file="$2" prompt="$3" body_file="$4"
  local api id maxp url
  api=$(jq -r '.api' <<<"$m"); id=$(jq -r '.id' <<<"$m"); maxp=$(jq -r '.max_tokens_param' <<<"$m")
  if [ "$api" = "openai-chat" ]; then
    url="$BASE_URL/v1/chat/completions"
    jq -n --arg id "$id" --rawfile sys "$system_file" --arg prompt "$prompt" --arg maxp "$maxp" --argjson mt "$MAX_TOKENS" \
      '{model: $id, messages: [{role: "system", content: $sys}, {role: "user", content: $prompt}]} + {($maxp): $mt}' > "$body_file"
  elif [ "$api" = "anthropic-messages" ]; then
    url="$BASE_URL/v1/messages"
    jq -n --arg id "$id" --rawfile sys "$system_file" --arg prompt "$prompt" --argjson mt "$MAX_TOKENS" \
      '{model: $id, max_tokens: $mt, system: $sys, messages: [{role: "user", content: $prompt}]}' > "$body_file"
  else
    echo "Unknown api: $api" >&2; return 2
  fi
  http_post "$url" "$body_file" "$body_file.resp"
}

# Visible-output rule (see spec). Applies the OpenAI / Anthropic shapes.
parse_response() { # model_json, resp_file -> JSON object on stdout
  local m="$1" resp="$2" api
  api=$(jq -r '.api' <<<"$m")
  if [ "$api" = "openai-chat" ]; then
    jq -c '
      (.choices[0].message.content // "") as $text
      | (.usage.prompt_tokens // null) as $p
      | (.usage.completion_tokens // null) as $c
      | (.usage.total_tokens // null) as $t
      | ((.usage.completion_tokens_details.reasoning_tokens) // 0) as $r
      | (.choices[0].finish_reason // null) as $fr
      | (if $p == null or $c == null then {status:"error", error:"no usage in response", visible:null}
         elif $t == $p + $c then {status:"ok", visible: ($c - $r), error:null}
         elif $t == $p + $c + $r then {status:"ok", visible: $c, error:null}
         else {status:"error", visible:null, error:"usage_ambiguous"} end) as $v
      | {status:$v.status, error:$v.error,
         visible_tokens:$v.visible, reasoning_tokens:$r, prompt_tokens:$p,
         visible_chars: ($text | length), finish_reason:$fr, text:$text}' "$resp"
  else
    jq -c '
      (([.content[]? | select(.type=="text") | .text] | join("")) // "") as $text
      | (.usage.input_tokens // null) as $p
      | (.usage.output_tokens // null) as $c
      | ((.usage.output_tokens_details.thinking_tokens) // 0) as $r
      | (.stop_reason // null) as $fr
      | (if $p == null or $c == null then {status:"error", error:"no usage in response", visible:null}
         else {status:"ok", visible: ($c - $r), error:null} end) as $v
      | {status:$v.status, error:$v.error,
         visible_tokens:$v.visible, reasoning_tokens:$r, prompt_tokens:$p,
         visible_chars: ($text | length), finish_reason:$fr, text:$text}' "$resp"
  fi
}

# ---- Model selection --------------------------------------------------------
mapfile -t ENABLED < <(jq -c '.[] | select(.enabled == true)' "$MODELS_FILE")
if [ -n "$ONLY_MODEL" ]; then
  mapfile -t ENABLED < <(jq -c --arg k "$ONLY_MODEL" '.[] | select(.key == $k and .enabled == true)' "$MODELS_FILE")
  [ "${#ENABLED[@]}" -gt 0 ] || { echo "Error: model '$ONLY_MODEL' not enabled in $MODELS_FILE" >&2; exit 2; }
fi
[ "${#ENABLED[@]}" -gt 0 ] || { echo "Error: no enabled models in $MODELS_FILE" >&2; exit 2; }

# ---- Preflight: one call per enabled model; abort naming failures ----------
echo "== Preflight (${#ENABLED[@]} models) =="
PREFLIGHT_FAILED=()
for m in "${ENABLED[@]}"; do
  key=$(jq -r '.key' <<<"$m")
  pf_body=$(mktemp)
  call_model "$m" "$ARM_DIR/vanilla.txt" "Say one sentence." "$pf_body"
  if [ "$HTTP_CODE" = "200" ]; then
    echo "  ok   $key"
  else
    msg=$(jq -r '(.error.message // .error // .message // "HTTP '"$HTTP_CODE"'")' "$pf_body.resp" 2>/dev/null | head -c 200)
    echo "  FAIL $key (HTTP $HTTP_CODE): $msg"
    PREFLIGHT_FAILED+=("$key")
  fi
  rm -f "$pf_body" "$pf_body.resp"
done
if [ "${#PREFLIGHT_FAILED[@]}" -gt 0 ]; then
  echo "Preflight failed for: ${PREFLIGHT_FAILED[*]}" >&2
  exit 1
fi
echo "Preflight passed."
if [ "$PREFLIGHT_ONLY" = 1 ]; then
  rm -rf "$ARM_DIR"
  exit 0
fi

# ---- Meta ------------------------------------------------------------------
GIT_SHA=$(git -C "$REPO_ROOT" rev-parse HEAD)
arm_sha() { sha256sum "$ARM_DIR/$1.txt" | cut -d' ' -f1; }
arm_bytes() { wc -c < "$ARM_DIR/$1.txt"; }
jq -n --arg date "$BENCH_DATE" --arg git_sha "$GIT_SHA" --arg base_url "$BASE_URL" \
  --argjson cycles "$CYCLES" --argjson max_tokens "$MAX_TOKENS" \
  --arg vanilla "$(arm_sha vanilla)" --arg counsel "$(arm_sha counsel)" --arg ephor "$(arm_sha ephor)" \
  --arg spartan "$(arm_sha spartan)" --arg leonidas "$(arm_sha leonidas)" \
  --argjson b_vanilla "$(arm_bytes vanilla)" --argjson b_counsel "$(arm_bytes counsel)" --argjson b_ephor "$(arm_bytes ephor)" \
  --argjson b_spartan "$(arm_bytes spartan)" --argjson b_leonidas "$(arm_bytes leonidas)" '
  {date: $date, git_sha: $git_sha, base_url: $base_url, cycles: $cycles, max_tokens: $max_tokens,
   api_key_source: "ENMAAS_API_KEY (env; never written to disk)",
   additionalContextLimit_note: "hooks/hooks.json sets additionalContextLimit:2500 on SessionStart and UserPromptSubmit. additionalContextLimit is a Codex (OpenAI) hooks.json field: per-handler token threshold at which oversized additionalContext is spilled to disk with a head-and-tail preview; NOT a truncation cap. Default 2500; 0 passes full context. It is NOT documented in the Claude Code hooks reference (code.claude.com/docs/en/hooks), which instead caps additionalContext / systemMessage / initialUserMessage / plain stdout at 10,000 characters each, saving the excess to a file and showing up to a 2,000-character preview. The Stoic Ephor SessionStart stdout is 4,637-5,390 bytes (well under the 10,000-character Claude Code cap). Whether it exceeds the approximate 2,500-token Codex spill threshold was not computed here; Codex would spill to a file rather than truncate. Meaningless to Claude Code; left unchanged in this item (D7).",
   gemini_flash_lite_note: "gemini-flash-lite-latest returned HTTP 404 on EnMaaS and is absent from /v1/models on 2026-12-14. User chose to substitute gemini-3.8-flash (flash, not lite).",
   token_accounting_note: "glm-5-3 and Inkling-2-Small report completion_tokens that INCLUDE reasoning_tokens (total == prompt + completion). gemini-3.8-flash reports reasoning OUTSIDE completion_tokens (total == prompt + completion + reasoning). gpt-6.2-sol reports reasoning_tokens 0. Token counts are not trusted alone; visible_chars recorded as a tokenizer-independent cross-check.",
   arms: {
     vanilla:  {sha256: $vanilla,  bytes: $b_vanilla,  source: "literal"},
     counsel:  {sha256: $counsel,  bytes: $b_counsel,  source: "node src/hooks/ephor-activate.js (EPHOR_DEFAULT_TIER=counsel, clean cwd/config)"},
     ephor:    {sha256: $ephor,    bytes: $b_ephor,    source: "node src/hooks/ephor-activate.js (EPHOR_DEFAULT_TIER=ephor, clean cwd/config)"},
     spartan:  {sha256: $spartan,  bytes: $b_spartan,  source: "node src/hooks/ephor-activate.js (EPHOR_DEFAULT_TIER=spartan, clean cwd/config)"},
     leonidas: {sha256: $leonidas, bytes: $b_leonidas, source: "node src/hooks/ephor-activate.js (EPHOR_DEFAULT_TIER=leonidas, clean cwd/config)"}
   }}' > "$OUT_ROOT/meta.json"

# ---- Run: model by model; cycles interleave arms within a model ------------
mapfile -t PROMPT_IDS < <(jq -r '.conversational[].id, .documents[].id' "$PROMPTS_FILE")

for m in "${ENABLED[@]}"; do
  key=$(jq -r '.key' <<<"$m")
  mdir="$OUT_ROOT/$key"
  mkdir -p "$mdir"
  RECORDS="$mdir/records.jsonl"
  : > "$RECORDS"
  echo "== Model $key =="
  for cycle in $(seq 1 "$CYCLES"); do
    for pid in "${PROMPT_IDS[@]}"; do
      prompt=$(jq -r --arg id "$pid" '.conversational[], .documents[] | select(.id == $id) | .prompt' "$PROMPTS_FILE")
      category=$(jq -r --arg id "$pid" '.conversational[], .documents[] | select(.id == $id) | .category' "$PROMPTS_FILE")
      for arm in "${ARMS[@]}"; do
        body=$(mktemp)
        call_model "$m" "$ARM_DIR/$arm.txt" "$prompt" "$body"
        http="$HTTP_CODE"
        if [ "$http" != "200" ]; then
          errmsg=$(jq -r '(.error.message // .error // .message // "HTTP '"$http"'")' "$body.resp" 2>/dev/null | head -c 500)
          jq -cn --arg model "$key" --argjson cycle "$cycle" --arg prompt_id "$pid" --arg category "$category" \
            --arg arm "$arm" --arg error "$errmsg" --arg finish "http_$http" \
            '{model:$model, cycle:$cycle, prompt_id:$prompt_id, category:$category, arm:$arm,
              status:"error", visible_tokens:null, reasoning_tokens:null, prompt_tokens:null,
              visible_chars:null, finish_reason:$finish, error:$error, text:null}' >> "$RECORDS"
          rm -f "$body" "$body.resp"
          continue
        fi
        parsed=$(parse_response "$m" "$body.resp") || parsed='{"status":"error","error":"response_parse_failed","visible_tokens":null,"reasoning_tokens":null,"prompt_tokens":null,"visible_chars":null,"finish_reason":null,"text":null}'
        status=$(jq -r '.status' <<<"$parsed")
        fr=$(jq -r '.finish_reason // ""' <<<"$parsed")
        case "$fr" in
          length|max_tokens|max_completion_tokens) status="truncated";;
        esac
        jq -c --arg model "$key" --argjson cycle "$cycle" --arg prompt_id "$pid" --arg category "$category" \
          --arg arm "$arm" --arg status "$status" \
          '. + {model:$model, cycle:$cycle, prompt_id:$prompt_id, category:$category, arm:$arm, status:$status}' \
          <<<"$parsed" >> "$RECORDS"
        rm -f "$body" "$body.resp"
      done
      printf '  cycle %s prompt %s done\n' "$cycle" "$pid"
    done
  done
  echo "  wrote $RECORDS ($(wc -l < "$RECORDS") records)"
done

rm -rf "$ARM_DIR"
echo "Baseline written under $OUT_ROOT"
