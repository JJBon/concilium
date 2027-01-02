#!/bin/sh
# Manual check of the gateway with pgjdbc (Metabase, DBeaver) and Npgsql (Power BI, Excel) in
# Docker, against the tests' fake MetricService (made-up metrics). Not run in CI.
#
#   scripts/gateway-drivers/run.sh [jdbc] [npgsql]     (both by default)
#
# The gateway listens on 127.0.0.1 only; the containers use the host's network, which reaches it
# with Docker Engine on Linux. Docker Desktop (macOS, Windows, WSL) needs its host networking
# turned on (Settings, Resources, Network); without it the drivers get "connection refused".
# Npgsql runs 4.0.10 (the version Power BI and Excel ship) and 8.0.6, with Trust Server
# Certificate=true because the certificate is self-signed; with validation on, Npgsql needs a
# certificate the client trusts (docs/gateway.md, "Power BI and Excel").
# Needs: docker, the repository's venv (python with concilium installed) and network access
# for the driver downloads (Maven Central, NuGet).
set -eu
here=$(cd "$(dirname "$0")" && pwd)
python=${PYTHON:-python}
port=${CHECK_PORT:-55433}
what=${*:-jdbc npgsql}
work=$(mktemp -d)
trap 'kill "$gw" 2>/dev/null || true; wait "$gw" 2>/dev/null || true; rm -rf "$work"' EXIT INT TERM

# a throwaway user with a random password, passed to the containers through the environment
CHECK_PASSWORD=$("$python" -c 'import secrets; print(secrets.token_urlsafe(18))')
export CHECK_PASSWORD CHECK_PORT="$port"
printf '%s\n' "$CHECK_PASSWORD" | "$python" -m concilium.cli serve --users "$work/users" --add-user check >/dev/null

"$python" "$here/fake_serve.py" "$port" "$work/users" &
gw=$!
sleep 3

for w in $what; do
  case "$w" in
    jdbc)
      echo "== pgjdbc 42.7.5"
      docker run --rm --network host -e CHECK_PASSWORD -e CHECK_PORT -v "$here:/w:ro" \
        eclipse-temurin:21-jdk sh -c '
          cd /tmp && curl -fsSLO https://repo1.maven.org/maven2/org/postgresql/postgresql/42.7.5/postgresql-42.7.5.jar &&
          cp /w/JdbcCheck.java . && javac JdbcCheck.java && java -cp .:postgresql-42.7.5.jar JdbcCheck'
      ;;
    npgsql)
      for v in 4.0.10 8.0.6; do
        echo "== Npgsql $v"
        docker run --rm --network host -e CHECK_PASSWORD -e CHECK_PORT -v "$here:/w:ro" \
          mcr.microsoft.com/dotnet/sdk:8.0 sh -c "
            mkdir /tmp/app && cd /tmp/app && dotnet new console -o . --force >/dev/null 2>&1 &&
            dotnet add package Npgsql --version $v >/dev/null && cp /w/NpgsqlCheck.cs Program.cs &&
            dotnet run 2>&1"
      done
      ;;
    *) echo "unknown check: $w (jdbc, npgsql)" >&2; exit 2 ;;
  esac
done
