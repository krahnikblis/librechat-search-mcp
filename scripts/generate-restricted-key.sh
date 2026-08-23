#!/usr/bin/env bash
set -Eeuo pipefail

# Run this script from the LibreChat directory.
#
# Example:
#   ./librechat-search-mcp/scripts/generate-restricted-key.sh
#
#   ./librechat-search-mcp/scripts/generate-restricted-key.sh \
#     --output .librechat-search-mcp.local.env

OUTPUT=''
FORCE=0

MEILI_CONTAINER="${MEILI_CONTAINER:-chat-meilisearch}"
MESSAGES_INDEX="${MEILI_MESSAGES_INDEX:-messages}"
CONVOS_INDEX="${MEILI_CONVOS_INDEX:-convos}"

ENV_FILE="${LIBRECHAT_ENV_FILE:-.env}"

# Response values populated by invoke_meili_request().
RESPONSE_STATUS=''
RESPONSE_BODY=''
RESPONSE_CURL_ERROR=''
RESPONSE_EXIT_CODE=0

usage() {
    cat <<'EOF'
Usage:
  generate-restricted-key.sh [--output PATH] [--force]

Options:
  -o, --output PATH  Write MEILI_MCP_KEY to PATH instead of only printing it
      --force        Permit overwriting an existing output file
  -h, --help         Show this help

The script must be run from the LibreChat directory and reads:
  ./.env

Optional environment variables:
  LIBRECHAT_ENV_FILE
  MEILI_CONTAINER
  MEILI_MESSAGES_INDEX
  MEILI_CONVOS_INDEX
EOF
}

fail() {
    printf 'Error: %s\n' "$*" >&2
    exit 1
}

info() {
    printf '\033[36m[info]\033[0m %s\n' "$*" >&2
}

warning() {
    printf '\033[33m[warning]\033[0m %s\n' "$*" >&2
}

red() {
    printf '\033[31m%s\033[0m\n' "$*" >&2
}

green() {
    printf '\033[32m%s\033[0m\n' "$*" >&2
}

yellow() {
    printf '\033[33m%s\033[0m\n' "$*" >&2
}

cleanup() {
    if [[ -n "${LOCAL_PAYLOAD_FILE:-}" && -e "$LOCAL_PAYLOAD_FILE" ]]; then
        rm -f -- "$LOCAL_PAYLOAD_FILE"
    fi

    if [[ -n "${CONTAINER_PAYLOAD_FILE:-}" ]]; then
        docker exec "$MEILI_CONTAINER" rm -f "$CONTAINER_PAYLOAD_FILE" \
            >/dev/null 2>&1 || true
    fi

    if [[ -n "${REQUEST_OUTPUT_FILE:-}" && -e "$REQUEST_OUTPUT_FILE" ]]; then
        rm -f -- "$REQUEST_OUTPUT_FILE"
    fi

    if [[ -n "${REQUEST_ERROR_FILE:-}" && -e "$REQUEST_ERROR_FILE" ]]; then
        rm -f -- "$REQUEST_ERROR_FILE"
    fi
}
trap cleanup EXIT

while (($# > 0)); do
    case "$1" in
        -o|--output)
            (($# >= 2)) || fail "--output requires a path"
            OUTPUT=$2
            shift 2
            ;;
        --force)
            FORCE=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            usage >&2
            fail "Unknown option: $1"
            ;;
    esac
done

command -v docker >/dev/null 2>&1 ||
    fail "The docker command was not found in PATH."

command -v curl >/dev/null 2>&1 ||
    fail "The curl command was not found in PATH."

command -v python3 >/dev/null 2>&1 ||
    fail "python3 is required to parse Meilisearch's JSON response."

[[ -f "$ENV_FILE" ]] ||
    fail "Could not find LibreChat's .env file: $ENV_FILE"

[[ -n "$MESSAGES_INDEX" ]] ||
    fail 'The messages index name is empty.'

[[ -n "$CONVOS_INDEX" ]] ||
    fail 'The conversations index name is empty.'

# Validate the output path before creating a Meilisearch key. This prevents
# creating an orphaned key if the requested output path is already occupied.
if [[ -n "$OUTPUT" ]]; then
    output_leaf="$(basename -- "$OUTPUT")"

    case "$output_leaf" in
        .env|.env.*)
            fail "Refusing to write the primary .env or an environment override file: $OUTPUT"
            ;;
    esac

    if [[ -e "$OUTPUT" && "$FORCE" -ne 1 ]]; then
        fail "Refusing to overwrite existing output file; use --force: $OUTPUT"
    fi
fi

# Reads the value after the first '=' from a dotenv file.
# The result is emitted on stdout.
read_dotenv_value() {
    local path=$1
    local wanted_name=$2

    awk -v wanted="$wanted_name" '
        /^[[:space:]]*#/ {
            next
        }

        {
            line = $0
            sub(/^[[:space:]]+/, "", line)

            if (substr(line, 1, 7) == "export ") {
                line = substr(line, 8)
                sub(/^[[:space:]]+/, "", line)
            }

            equals = index(line, "=")

            if (equals < 2) {
                next
            }

            key = substr(line, 1, equals - 1)
            gsub(/^[[:space:]]+|[[:space:]]+$/, "", key)

            if (key != wanted) {
                next
            }

            # Everything after the first "=" is the value. This preserves
            # additional "=" characters in the value.
            value = substr(line, equals + 1)

            sub(/^[[:space:]]+/, "", value)
            sub(/[[:space:]]+$/, "", value)

            # Remove matching surrounding double quotes.
            first = substr(value, 1, 1)
            last = substr(value, length(value), 1)

            if (first == "\"" && last == "\"") {
                value = substr(value, 2, length(value) - 2)
            }
            else {
                # Remove matching surrounding single quotes without using
                # non-portable \x27 syntax.
                single_quote = sprintf("%c", 39)
                if (first == single_quote && last == single_quote) {
                    value = substr(value, 2, length(value) - 2)
                }
            }

            print value
            exit
        }
    ' "$path"
}

env_value_contains_inline_comment() {
    local name=$1
    local value=$2

    if [[ "$value" =~ [[:space:]]+# ]]; then
        warning "$name appears to contain an inline comment."
        warning 'Inline comments are not removed because they may be part of a secret.'
    fi
}

sha256_fingerprint() {
    if command -v sha256sum >/dev/null 2>&1; then
        printf '%s' "$1" | sha256sum | awk '{print $1}'
    elif command -v shasum >/dev/null 2>&1; then
        printf '%s' "$1" | shasum -a 256 | awk '{print $1}'
    else
        printf 'unavailable'
    fi
}

docker inspect "$MEILI_CONTAINER" >/dev/null 2>&1 ||
    fail "The Meilisearch container was not found: $MEILI_CONTAINER"

container_running="$(
    docker inspect --format '{{.State.Running}}' "$MEILI_CONTAINER" 2>/dev/null
)" || fail "Could not inspect container: $MEILI_CONTAINER"

[[ "$container_running" == "true" ]] ||
    fail "The Meilisearch container exists but is not running: $MEILI_CONTAINER"

info "Working directory: $(pwd)"
info "Environment file: $ENV_FILE"
info "Meilisearch container: $MEILI_CONTAINER"
info "Messages index: $MESSAGES_INDEX"
info "Conversations index: $CONVOS_INDEX"

host_entry="$(read_dotenv_value "$ENV_FILE" MEILI_HOST)"
master_key="$(read_dotenv_value "$ENV_FILE" MEILI_MASTER_KEY)"

[[ -n "$host_entry" ]] ||
    fail "MEILI_HOST was not found in $ENV_FILE."

[[ -n "$master_key" ]] ||
    fail "MEILI_MASTER_KEY was not found in $ENV_FILE."

env_value_contains_inline_comment MEILI_HOST "$host_entry"
env_value_contains_inline_comment MEILI_MASTER_KEY "$master_key"

meili_host="$(printf '%s' "$host_entry" | sed 's/[[:space:]]\+$//')"
meili_host="${meili_host%/}"

# 0.0.0.0 is a server bind address, not a client destination. Since all
# requests are executed inside the Meilisearch container, use loopback.
if [[ "$meili_host" =~ ^https?://0\.0\.0\.0([:/]|$) ]]; then
    meili_host="${meili_host/0.0.0.0/127.0.0.1}"
    warning 'MEILI_HOST used 0.0.0.0; using loopback for in-container requests.'
fi

[[ -n "$meili_host" ]] ||
    fail "MEILI_HOST was found in $ENV_FILE but its value is empty."

[[ "$meili_host" =~ ^https?:// ]] ||
    warning "MEILI_HOST does not appear to start with http:// or https://: $meili_host"

info "MEILI_HOST from .env: $host_entry"
info "API URL used inside $MEILI_CONTAINER: $meili_host"
info "MEILI_MASTER_KEY length: ${#master_key}"
info "MEILI_MASTER_KEY SHA-256: $(sha256_fingerprint "$master_key")"

if [[ "$master_key" == *"="* ]]; then
    info 'MEILI_MASTER_KEY contains "="; characters after the first "=" were preserved.'
fi

# ---------------------------------------------------------------------------
# Meilisearch request helper
#
# Executes curl directly inside the Meilisearch container. No shell script is
# passed through docker exec, avoiding Windows PowerShell quoting issues for
# users running the script under WSL/Git Bash or similar environments.
# ---------------------------------------------------------------------------

invoke_meili_request() {
    local method=$1
    local path=$2
    local api_key=${3:-}
    local body=${4:-}
    local url="${meili_host}${path}"

    REQUEST_OUTPUT_FILE="$(mktemp)"
    REQUEST_ERROR_FILE="$(mktemp)"

    local curl_args=(
        -sS
        -X "$method"
        -H "Authorization: Bearer $api_key"
        -H 'Accept: application/json'
        -w '__HTTP_STATUS__:%{http_code}'
    )

    if [[ -n "$body" ]]; then
        curl_args+=(
            -H 'Content-Type: application/json'
            --data-raw "$body"
        )
    fi

    curl_args+=("$url")

    set +e
    docker exec "$MEILI_CONTAINER" curl "${curl_args[@]}" \
        >"$REQUEST_OUTPUT_FILE" \
        2>"$REQUEST_ERROR_FILE"
    RESPONSE_EXIT_CODE=$?
    set -e

    local text
    local status_line
    local marker='__HTTP_STATUS__:'

    text="$(cat "$REQUEST_OUTPUT_FILE")"
    RESPONSE_CURL_ERROR="$(cat "$REQUEST_ERROR_FILE")"

    if [[ "$text" == *"$marker"* ]]; then
        status_line="${text##*$marker}"
        RESPONSE_STATUS="${status_line:0:3}"
        RESPONSE_BODY="${text%"$marker"*}"
        RESPONSE_BODY="$(printf '%s' "$RESPONSE_BODY" | sed 's/[[:space:]]*$//')"
    else
        RESPONSE_STATUS=''
        RESPONSE_BODY="$text"
    fi

    rm -f -- "$REQUEST_OUTPUT_FILE" "$REQUEST_ERROR_FILE"
    REQUEST_OUTPUT_FILE=''
    REQUEST_ERROR_FILE=''
}

# ---------------------------------------------------------------------------
# Initial diagnostics
# ---------------------------------------------------------------------------

info 'Testing Meilisearch connectivity from inside the container.'

invoke_meili_request GET /health ''

if [[ "$RESPONSE_EXIT_CODE" -ne 0 ]]; then
    fail "Could not run curl inside $MEILI_CONTAINER: $RESPONSE_CURL_ERROR"
fi

if [[ "$RESPONSE_STATUS" != '200' ]]; then
    fail "Meilisearch health check failed: HTTP $RESPONSE_STATUS"
fi

green '  PASS  /health -> HTTP 200'

info 'Testing the MEILI_MASTER_KEY read from .env.'

invoke_meili_request GET /version "$master_key"

if [[ "$RESPONSE_STATUS" != '200' ]]; then
    fail "The MEILI_MASTER_KEY read from .env was rejected by Meilisearch.

HTTP status: $RESPONSE_STATUS
.env file: $ENV_FILE
Key length: ${#master_key}
Key SHA-256: $(sha256_fingerprint "$master_key")
Response:
$RESPONSE_BODY

Possible causes:
- the .env value is not the key used by the running Meilisearch data;
- the value contains accidental whitespace or an inline comment;
- MEILI_HOST points to a different Meilisearch instance;
- the existing Meilisearch data was initialized with another key."
fi

green '  PASS  .env master key accepted by /version'

# ---------------------------------------------------------------------------
# Create restricted key
# ---------------------------------------------------------------------------

if ! command -v mktemp >/dev/null 2>&1; then
    fail 'mktemp is required to create the temporary payload file.'
fi

payload="$(
    MESSAGES_INDEX="$MESSAGES_INDEX" \
    CONVOS_INDEX="$CONVOS_INDEX" \
    python3 - <<'PY'
import json
import os

payload = {
    "description": "LibreChat MCP search and read-only diagnostics",
    "actions": [
        "search",
        "stats.get",
        "metrics.get",
        "indexes.get",
        "settings.get",
        "version",
    ],
    "indexes": [
        os.environ["MESSAGES_INDEX"],
        os.environ["CONVOS_INDEX"],
    ],
    "expiresAt": None,
}

print(json.dumps(payload, separators=(",", ":")))
PY
)" || fail 'Could not construct the Meilisearch key payload.'

info "Key contract payload: $payload"
info "Creating restricted key in $MEILI_CONTAINER."

LOCAL_PAYLOAD_FILE="$(mktemp)"
CONTAINER_PAYLOAD_FILE="/tmp/meilisearch-key-payload-$(date +%s)-$$.json"

printf '%s\n' "$payload" >"$LOCAL_PAYLOAD_FILE"

docker cp "$LOCAL_PAYLOAD_FILE" \
    "${MEILI_CONTAINER}:${CONTAINER_PAYLOAD_FILE}" \
    >/dev/null ||
    fail "Could not copy the key-creation payload into $MEILI_CONTAINER."

create_output_file="$(mktemp)"
create_error_file="$(mktemp)"

set +e
docker exec "$MEILI_CONTAINER" curl \
    -sS \
    -X POST \
    -H "Authorization: Bearer $master_key" \
    -H 'Content-Type: application/json' \
    --data-binary "@${CONTAINER_PAYLOAD_FILE}" \
    -w $'\n__HTTP_STATUS__:%{http_code}' \
    "${meili_host}/keys" \
    >"$create_output_file" \
    2>"$create_error_file"
create_exit_code=$?
set -e

create_text="$(cat "$create_output_file")"
create_curl_error="$(cat "$create_error_file")"

rm -f -- "$create_output_file" "$create_error_file"

create_status_match="$(
    printf '%s' "$create_text" |
        sed -n 's/^__HTTP_STATUS__:\([0-9][0-9][0-9]\)$/\1/p' |
        tail -n 1
)"

if [[ -z "$create_status_match" ]]; then
    fail "The key-creation request did not return an HTTP status.

Docker/curl exit code: $create_exit_code
curl error:
$create_curl_error
Output:
$create_text"
fi

create_status="$create_status_match"
create_body="${create_text%$'\n'__HTTP_STATUS__:*}"
create_body="$(printf '%s' "$create_body" | sed 's/[[:space:]]*$//')"

if [[ "$create_exit_code" -ne 0 || "$create_status" != '200' && "$create_status" != '201' ]]; then
    fail "Meilisearch rejected restricted-key creation.

HTTP status: $create_status
Response:
$create_body
curl error:
$create_curl_error"
fi

created_key="$(
    CREATE_BODY="$create_body" python3 - <<'PY'
import json
import os
import sys

try:
    response = json.loads(os.environ["CREATE_BODY"])
except Exception as exc:
    print(f"Meilisearch returned invalid JSON: {exc}", file=sys.stderr)
    sys.exit(1)

key = response.get("key")

if not isinstance(key, str) or not key:
    print("Meilisearch response did not contain a key", file=sys.stderr)
    sys.exit(1)

print(key)
PY
)" || fail "Could not extract the generated Meilisearch key."

info 'Restricted key created successfully.'
info "Generated key length: ${#created_key}"

# ---------------------------------------------------------------------------
# Validate restricted key
# ---------------------------------------------------------------------------

info 'Validating read-only key contract.'

paths=(
    '/health'
    '/version'
    '/stats'
    '/metrics'
    '/indexes'
    "/indexes/${MESSAGES_INDEX}/settings"
    "/indexes/${CONVOS_INDEX}/settings"
)

validation_failures=()

test_read_only_endpoint() {
    local path=$1

    invoke_meili_request GET "$path" "$created_key"

    if [[ "$RESPONSE_STATUS" == '200' ]]; then
        green "  PASS  $path -> HTTP 200"
        return 0
    fi

    red "  FAIL  $path -> HTTP ${RESPONSE_STATUS:-unknown}"

    if [[ -n "$RESPONSE_BODY" ]]; then
        red "        $RESPONSE_BODY"
    fi

    if [[ -n "$RESPONSE_CURL_ERROR" ]]; then
        red "        curl: $RESPONSE_CURL_ERROR"
    fi

    validation_failures+=(
        "$path returned HTTP ${RESPONSE_STATUS:-unknown}"
    )

    return 1
}

for path in "${paths[@]}"; do
    test_read_only_endpoint "$path" || true
done

info 'Testing that document deletion is rejected.'

delete_path="/indexes/${MESSAGES_INDEX}/documents/__mcp_read_only_probe__"

invoke_meili_request DELETE "$delete_path" "$created_key"

if [[ "$RESPONSE_EXIT_CODE" -ne 0 ]]; then
    red "  FAIL  DELETE $delete_path -> curl/docker failure"

    if [[ -n "$RESPONSE_CURL_ERROR" ]]; then
        red "        curl: $RESPONSE_CURL_ERROR"
    fi

    validation_failures+=('Delete probe could not be executed')
elif [[ "$RESPONSE_STATUS" == '401' || "$RESPONSE_STATUS" == '403' ]]; then
    green "  PASS  DELETE $delete_path -> HTTP $RESPONSE_STATUS"
else
    red "  FAIL  DELETE $delete_path -> HTTP ${RESPONSE_STATUS:-unknown}"

    if [[ -n "$RESPONSE_BODY" ]]; then
        red "        $RESPONSE_BODY"
    fi

    validation_failures+=(
        "Delete probe was not rejected: HTTP ${RESPONSE_STATUS:-unknown}"
    )
fi

if ((${#validation_failures[@]} > 0)); then
    printf '\n' >&2
    red 'Restricted key was created, but one or more validation checks failed:'

    for failure in "${validation_failures[@]}"; do
        red "  - $failure"
    done

    printf '\n' >&2
    yellow 'The key will still be returned below. Do not deploy it until the failures are understood.'
else
    printf '\n' >&2
    green 'Restricted key validation succeeded.'
fi

# ---------------------------------------------------------------------------
# Save or print generated key
# ---------------------------------------------------------------------------

if [[ -z "$OUTPUT" ]]; then
    # Diagnostics go to stderr; only the secret goes to stdout.
    printf '%s\n' "$created_key"
    exit 0
fi

if ((${#validation_failures[@]} > 0)); then
    yellow 'The key will be written to the output file, but one or more validation checks failed.'
fi

output_parent="$(dirname -- "$OUTPUT")"
mkdir -p -- "$output_parent"

umask 077
temporary_output="$(mktemp "${OUTPUT}.tmp.XXXXXX")"

{
    printf '# Local secret; do not commit.\n'
    printf 'MEILI_MCP_KEY=%s\n' "$created_key"
} >"$temporary_output"

chmod 600 "$temporary_output" 2>/dev/null || true

if [[ -e "$OUTPUT" && "$FORCE" -ne 1 ]]; then
    rm -f -- "$temporary_output"
    fail "Refusing to overwrite existing output file: $OUTPUT"
fi

mv -f -- "$temporary_output" "$OUTPUT"
chmod 600 "$OUTPUT" 2>/dev/null || true

info "Wrote MEILI_MCP_KEY to $OUTPUT."

# The script returns success after creating and returning the key,
# even when a non-security diagnostic such as /metrics is unavailable.
exit 0