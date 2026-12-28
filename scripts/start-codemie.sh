#!/usr/bin/env bash
# Starts a throwaway CodeMie (the public standalone image) and its PostgreSQL in Docker for the CLI Analytics tests.
# Used by .github/workflows/cli-analytics.yml; works the same on a developer machine.
#
#   scripts/start-codemie.sh         start, wait until CodeMie answers
#   scripts/start-codemie.sh stop    remove both containers and all their data
#
# Settings (environment):
#   CODEMIE_IMAGE    image to start, required
#   CODEMIE_PORT     local port, default 8080
#   CODEMIE_NAME     prefix of the container and network names, default codemie-tests
#   AUTH_USERNAME, AUTH_PASSWORD    administrator to create, required; the harness reads the same two
set -euo pipefail

name=${CODEMIE_NAME:-codemie-tests}
port=${CODEMIE_PORT:-8080}

if [ "${1:-start}" = stop ]; then
    docker rm -fv "$name-app" "$name-db" >/dev/null 2>&1 || true
    docker network rm "$name" >/dev/null 2>&1 || true
    exit 0
fi

: "${CODEMIE_IMAGE:?set the image to start}" "${AUTH_USERNAME:?}" "${AUTH_PASSWORD:?}"

docker network create "$name" >/dev/null
docker run -d --name "$name-db" --network "$name" --tmpfs /var/lib/postgresql/data \
    -e POSTGRES_PASSWORD=postgres postgres:17 >/dev/null
for _ in $(seq 60); do
    docker exec "$name-db" pg_isready -q -h 127.0.0.1 -U postgres && break
    sleep 1
done

# The price catalog in the image has no one-hour cache write price, and the tests need a model that has every
# price. Add it at 1.6 times the five-minute price, the usual ratio.
catalog=/app/backend/config/llms/llm-aws-config.yaml
docker create --name "$name-app" --network "$name" -p "127.0.0.1:$port:8080" \
    -e ENV=development -e IDP_PROVIDER=local -e ENABLE_USER_MANAGEMENT=true \
    -e SUPERADMIN_EMAIL="$AUTH_USERNAME" -e SUPERADMIN_PASSWORD="$AUTH_PASSWORD" \
    -e RATE_LIMIT_LOGIN=200/minute -e FRONTEND_URL="http://localhost:$port" \
    -e PG_URL="postgresql://postgres:postgres@$name-db:5432/postgres" \
    -e MODELS_ENV=aws -e AWS_DEFAULT_REGION=us-east-1 -e AWS_EC2_METADATA_DISABLED=true \
    -e FEATURE_CLI_ANALYTICS=true -e CLI_ANALYTICS_ROLLUP_REFRESH_SECONDS=5 \
    "$CODEMIE_IMAGE" >/dev/null
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
docker cp -q "$name-app:$catalog" "$work/original.yaml"
awk '{ print }
     $1 == "cache_creation_input_token_cost:" {
         match($0, /^ */)
         printf "%*scache_creation_input_token_cost_above_1hr: %.12f\n", RLENGTH, "", $2 * 1.6
         added++
     }
     END { if (!added) { print "no cache write price in the catalog" > "/dev/stderr"; exit 1 } }' \
    "$work/original.yaml" >"$work/catalog.yaml"
chmod 644 "$work/catalog.yaml"
docker cp -q "$work/catalog.yaml" "$name-app:$catalog"
docker start "$name-app" >/dev/null

login=$(python3 -c 'import json, os
print(json.dumps({"email": os.environ["AUTH_USERNAME"], "password": os.environ["AUTH_PASSWORD"]}))')
for i in $(seq 180); do
    if curl -sf -o /dev/null -m 5 "http://127.0.0.1:$port/v1/healthcheck"; then
        # CodeMie also starts when it could not create the administrator, for example because of a weak password.
        if curl -sf -o /dev/null -m 10 -H 'Content-Type: application/json' -d "$login" \
            "http://127.0.0.1:$port/v1/local-auth/login"; then
            echo "CodeMie is ready on http://127.0.0.1:$port after about $i s"
            exit 0
        fi
        echo "CodeMie answers, but $AUTH_USERNAME cannot sign in." >&2
        break
    fi
    [ "$(docker inspect -f '{{.State.Running}}' "$name-app")" = true ] || break
    sleep 1
done
echo "CodeMie is not usable. Last log lines:" >&2
docker logs --tail 60 "$name-app" >&2
exit 1
