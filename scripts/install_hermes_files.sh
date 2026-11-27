#!/bin/sh
# Copy the assistant's Hermes files from this repository into $HERMES_HOME.
# The repository is the source of truth; HERMES_HOME is only the runtime copy
# (local development: ~/.a3-hermes/home; container: set by the Dockerfile).
#
#   hermes/config.yaml               -> $HERMES_HOME/config.yaml
#   personalization/SOUL.md          -> $HERMES_HOME/SOUL.md
#   personalization/memories/USER.md -> $HERMES_HOME/memories/USER.md   (seed, only if missing or empty)
#   hermes/plugins/a3-assistant/     -> $HERMES_HOME/plugins/a3-assistant/
#   skills/<name>/                   -> $HERMES_HOME/skills/<name>/
#   hermes/scripts/*.py              -> $HERMES_HOME/scripts/   (cron job scripts)
#
# Secrets are not copied: $HERMES_HOME/.env (local) or Secret Manager (deployed) holds them.
# Learned memory is never overwritten: the USER.md seed is copied only when there is no memory yet.
# state.db is never touched.
# Usage: HERMES_HOME=~/.a3-hermes/home scripts/install_hermes_files.sh
set -eu

: "${HERMES_HOME:?set HERMES_HOME}"
repo=$(cd "$(dirname "$0")/.." && pwd)

install -d -m 700 "$HERMES_HOME" "$HERMES_HOME/plugins" "$HERMES_HOME/skills" "$HERMES_HOME/scripts"
install -m 600 "$repo/hermes/config.yaml" "$HERMES_HOME/config.yaml"
install -m 600 "$repo/personalization/SOUL.md" "$HERMES_HOME/SOUL.md"
install -d -m 700 "$HERMES_HOME/memories"
if [ ! -s "$HERMES_HOME/memories/USER.md" ]; then
  install -m 600 "$repo/personalization/memories/USER.md" "$HERMES_HOME/memories/USER.md"
  echo "seeded memories/USER.md from personalization/memories/USER.md"
fi

rm -rf "$HERMES_HOME/plugins/a3-assistant"
mkdir -p "$HERMES_HOME/plugins/a3-assistant"
for f in "$repo"/hermes/plugins/a3-assistant/*.py "$repo"/hermes/plugins/a3-assistant/plugin.yaml; do
  install -m 600 "$f" "$HERMES_HOME/plugins/a3-assistant/"
done

for f in "$repo"/hermes/scripts/*.py; do
  install -m 600 "$f" "$HERMES_HOME/scripts/"
done

for d in "$repo"/skills/*/; do
  name=$(basename "$d")
  rm -rf "$HERMES_HOME/skills/$name"
  mkdir -p "$HERMES_HOME/skills/$name"
  cp -R "$d". "$HERMES_HOME/skills/$name/"
done

echo "installed config.yaml, SOUL.md, plugin a3-assistant, cron scripts and skills: $(ls "$repo/skills" | tr '\n' ' ')"
