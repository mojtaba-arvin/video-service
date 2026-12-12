#!/usr/bin/env bash
# Canonical generic build task. Identical in every target repository; no project edits.
set -Eeuo pipefail
set +x

fail() { printf 'UNSUPPORTED_BUILD_LAYOUT: %s\n' "$*" >&2; exit 2; }
has_make_target() {
  command -v make >/dev/null 2>&1 && [[ -f Makefile ]] && make -n "$1" >/dev/null 2>&1
}

if has_make_target build; then exec make build; fi

if [[ -f package.json ]]; then
  command -v node >/dev/null 2>&1 || fail "Node.js is unavailable on the runner."
  node -e 'const p=require("./package.json"); if(!p.scripts || !p.scripts.build) process.exit(2)' || fail "package.json has no build script."
  if [[ -f pnpm-lock.yaml ]]; then
    corepack pnpm install --frozen-lockfile
    exec corepack pnpm build
  elif [[ -f yarn.lock ]]; then
    corepack yarn install --immutable
    exec corepack yarn build
  elif [[ -f package-lock.json || -f npm-shrinkwrap.json ]]; then
    npm ci
    exec npm run build
  else
    fail "Node project has no recognized lockfile; refusing an unpinned dependency install."
  fi
fi

if [[ -f go.mod ]]; then
  command -v go >/dev/null 2>&1 || fail "Go is unavailable on the runner."
  exec go build ./...
fi

if [[ -f Cargo.toml ]]; then
  command -v cargo >/dev/null 2>&1 || fail "Rust/Cargo is unavailable on the runner."
  exec cargo build --locked
fi

if [[ -f pom.xml ]]; then
  if [[ -x ./mvnw ]]; then exec ./mvnw --batch-mode -DskipTests package; fi
  command -v mvn >/dev/null 2>&1 || fail "Maven is unavailable and no Maven wrapper exists."
  exec mvn --batch-mode -DskipTests package
fi

if [[ -f gradlew ]]; then exec ./gradlew build -x test; fi
if [[ -f build.gradle || -f build.gradle.kts ]]; then
  command -v gradle >/dev/null 2>&1 || fail "Gradle is unavailable and no wrapper exists."
  exec gradle build -x test
fi

if find . -maxdepth 3 -type f \( -name '*.sln' -o -name '*.csproj' \) -print -quit | grep -q .; then
  command -v dotnet >/dev/null 2>&1 || fail ".NET SDK is unavailable on the runner."
  exec dotnet build
fi

if [[ -f pyproject.toml || -f setup.cfg || -f setup.py ]]; then
  command -v python3 >/dev/null 2>&1 || fail "Python 3 is unavailable on the runner."
  python3 -m pip install --disable-pip-version-check build
  exec python3 -m build
fi

fail "No supported build convention was detected. Do not customize this script; add a standard project build entry point."
