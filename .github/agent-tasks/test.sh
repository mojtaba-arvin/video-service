#!/usr/bin/env bash
# Canonical generic test task. Identical in every target repository; no project edits.
set -Eeuo pipefail
set +x

fail() { printf 'UNSUPPORTED_TEST_LAYOUT: %s\n' "$*" >&2; exit 2; }
has_make_target() {
  command -v make >/dev/null 2>&1 && [[ -f Makefile ]] && make -n "$1" >/dev/null 2>&1
}

if has_make_target test; then
  exec make test
fi

if [[ -f package.json ]]; then
  command -v node >/dev/null 2>&1 || fail "Node.js is unavailable on the runner."
  node -e 'const p=require("./package.json"); if(!p.scripts || !p.scripts.test) process.exit(2)' || fail "package.json has no test script."
  if [[ -f pnpm-lock.yaml ]]; then
    corepack pnpm install --frozen-lockfile
    exec corepack pnpm test
  elif [[ -f yarn.lock ]]; then
    corepack yarn install --immutable
    exec corepack yarn test
  elif [[ -f package-lock.json || -f npm-shrinkwrap.json ]]; then
    npm ci
    exec npm test
  else
    fail "Node project has no recognized lockfile; refusing an unpinned dependency install."
  fi
fi

if [[ -f go.mod ]]; then
  command -v go >/dev/null 2>&1 || fail "Go is unavailable on the runner."
  exec go test ./...
fi

if [[ -f Cargo.toml ]]; then
  command -v cargo >/dev/null 2>&1 || fail "Rust/Cargo is unavailable on the runner."
  exec cargo test --locked
fi

if [[ -f pom.xml ]]; then
  if [[ -x ./mvnw ]]; then exec ./mvnw --batch-mode test; fi
  command -v mvn >/dev/null 2>&1 || fail "Maven is unavailable and no Maven wrapper exists."
  exec mvn --batch-mode test
fi

if [[ -f gradlew ]]; then exec ./gradlew test; fi
if [[ -f build.gradle || -f build.gradle.kts ]]; then
  command -v gradle >/dev/null 2>&1 || fail "Gradle is unavailable and no wrapper exists."
  exec gradle test
fi

if find . -maxdepth 3 -type f \( -name '*.sln' -o -name '*.csproj' \) -print -quit | grep -q .; then
  command -v dotnet >/dev/null 2>&1 || fail ".NET SDK is unavailable on the runner."
  exec dotnet test
fi

if [[ -f pyproject.toml || -f setup.cfg || -f setup.py || -f requirements.txt || -f requirements-dev.txt || -f requirements-test.txt ]]; then
  command -v python3 >/dev/null 2>&1 || fail "Python 3 is unavailable on the runner."
  if [[ -f requirements.txt ]]; then python3 -m pip install --disable-pip-version-check -r requirements.txt; fi
  if [[ -f requirements-dev.txt ]]; then python3 -m pip install --disable-pip-version-check -r requirements-dev.txt; fi
  if [[ -f requirements-test.txt ]]; then python3 -m pip install --disable-pip-version-check -r requirements-test.txt; fi
  if python3 -m pytest --version >/dev/null 2>&1; then exec python3 -m pytest; fi
  exec python3 -m unittest discover -v
fi

fail "No supported test convention was detected. Do not customize this script; add a standard project test entry point."
