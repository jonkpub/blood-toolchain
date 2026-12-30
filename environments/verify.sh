#!/usr/bin/env bash
set -euo pipefail
[[ $# == 1 && ( $1 == headless || $1 == agent ) ]] || exit 2
export PATH="$HOME/.local/bin:$PATH"
[[ $(blood --version) == 'blood 0.0.28 '* ]]
[[ $(thorn --version) == 'thorn 0.3.12' ]]
[[ $(casket --version) == 'casket 0.1.0' ]]
for tool in blood thorn casket sqlite3 blood-tools bgrep bfd bdu bjq bawk bdiff bsort bcsv btoml bpm bbat bfzf bsed bwc bmd bhash bbench bsqlite blood-sd blood-loc; do command -v "$tool"; "$tool" --version; done
[[ $(printf 'x\ny\n' | bgrep -n '^y$') == '2:y' ]]
[[ $(printf '{"v":[2,3]}\n' | bjq -r '.v | add') == 5 ]]
[[ $(printf 'one\ntwo\n' | bfzf two) == two ]]
[[ $(printf 'one\ntwo\n' | bwc -l) == 2 ]]
[[ $(printf 'test\n' | bsed 's/test/ok/') == ok ]]
[[ $(bsqlite :memory: 'SELECT 42;') == 42 ]]
if [[ $1 == agent ]]; then
  root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
  [[ -L "$HOME/.agents/skills/blood" && $(readlink "$HOME/.agents/skills/blood") == "$root/.build/runtime/blood/share/skill" && -f "$HOME/.agents/skills/blood/SKILL.md" && -f "$HOME/.agents/skills/blood/.version" && $(cat "$HOME/.agents/skills/blood/.version") == 0.0.28 ]] || {
    printf 'Blood skill does not match the compiler; existing user data preserved.\n' >&2
    exit 1
  }

fi
