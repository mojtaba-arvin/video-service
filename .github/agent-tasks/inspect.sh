#!/usr/bin/env bash
# Canonical, read-only repository inspection task. Identical in every target repository.
set -Eeuo pipefail
set +x

printf 'Repository inspection (read-only)\n'
printf 'Commit: '; git rev-parse HEAD
printf 'Branch/ref: '; git branch --show-current || true
printf '\nTop-level files:\n'
find . -maxdepth 2 -type f \
  ! -path './.git/*' \
  ! -path './.github/agent-policy.json' \
  | LC_ALL=C sort | sed -n '1,200p'
printf '\nDetected project manifests:\n'
for file in pyproject.toml setup.py setup.cfg requirements.txt package.json pnpm-lock.yaml yarn.lock package-lock.json go.mod Cargo.toml pom.xml build.gradle build.gradle.kts settings.gradle settings.gradle.kts '*.sln' '*.csproj' Makefile; do
  find . -maxdepth 3 -type f -name "$file" -print 2>/dev/null
done | LC_ALL=C sort -u
printf '\nWorking tree status:\n'
git status --short
