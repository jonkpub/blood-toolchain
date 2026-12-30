#!/usr/bin/env bash
# Composable environment targets; no workstation config in headless/agent.
set -Eeuo pipefail
original_args=("$@")
umask 077
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
die(){ printf 'environment: %s\n' "$*" >&2; exit 1; }
usage(){ printf '%s\n' 'Usage: bash environments/setup.sh headless|agent [--apply] [--skip-packages]' 'Default: preview. Linux x86_64 only. Agent also links the compiler skill and updates the release report.'; }
[[ $# -ge 1 && ( $1 == headless || $1 == agent ) ]] || { usage; exit 2; }
profile=$1; shift
apply=no; packages=auto
while (( $# )); do
  case "$1" in
    --apply) apply=yes ;;
    --skip-packages) packages=no ;;
    *) usage; exit 2 ;;
  esac
  shift
done
[[ $(uname -s) == Linux ]] || die 'headless and agent currently support glibc Linux; use bin/install on macOS'
if command -v getconf >/dev/null; then getconf GNU_LIBC_VERSION >/dev/null 2>&1 || die "requires glibc; use a compatible provider image"; fi
[[ $(uname -m) == x86_64 ]] || die 'headless stack currently verified/pinned for Linux x86_64 (Thorn has no ARM64 pin)'
[[ "$HOME" == /* && "$HOME" != / && -d "$HOME" && $(cd "$HOME" && pwd -P) == "$HOME" ]] || die 'HOME must be a canonical absolute directory'
printf 'Profile: %s. CLI packages, pinned Blood/Thorn/Casket, SQLite, 21 Blood tools, release reporter.\n' "$profile"
[[ "$profile" == agent ]] && printf 'Add compiler skill and release report.\n'
printf 'No desktop UI, provider credentials, shell replacement, service startup, or upstream enrollment.\n'
[[ "$apply" == yes ]] || exit 0
# Reuse an already provisioned container. If tools are absent, install only
# through an available authorized package manager or give the agent a handoff.
if [[ "$packages" == auto ]]; then
  packages=no
  for command in git sqlite3 curl zsh shasum tar clang cc python3; do
    if ! command -v "$command" >/dev/null; then packages=yes; break; fi
  done
fi
safe_dir(){ local p=$1; [[ ! -L "$p" && ( ! -e "$p" || -d "$p" ) ]] || die "unsafe directory: $p"; mkdir -p -- "$p"; }
for p in "$root/.build" "$root/.build/runtime" "$root/.build/blood-bin" "$HOME/.local" "$HOME/.local/bin"; do safe_dir "$p"; done
store="$root/.build/runtime"; dest="$HOME/.local/bin"

if [[ "$packages" == yes ]]; then
  elevate=()
  if (( EUID != 0 )); then
    command -v sudo >/dev/null && sudo -n true || die 'missing prerequisites; install via provider image/setup with authorized package permissions'
    elevate=(sudo -n)
  fi
  if command -v apt-get >/dev/null; then
    "${elevate[@]}" apt-get update
    "${elevate[@]}" apt-get install -y --no-install-recommends git sqlite3 curl ca-certificates zsh perl tar gzip unzip build-essential clang lld pkg-config python3 ripgrep jq
  elif command -v dnf >/dev/null; then
    "${elevate[@]}" dnf install -y git sqlite perl-Unicode-Normalize perl-JSON-PP curl ca-certificates zsh perl-Digest-SHA tar gzip unzip gcc clang lld make pkgconf-pkg-config python3 ripgrep jq
  elif command -v pacman >/dev/null; then
    "${elevate[@]}" pacman -S --needed --noconfirm git sqlite curl ca-certificates zsh perl tar gzip unzip base-devel clang lld pkgconf python ripgrep jq
  else
    die 'missing prerequisites; install them in the provider image, then retry --skip-packages'
  fi
fi
for command in git sqlite3 curl zsh shasum tar clang cc python3; do command -v "$command" >/dev/null || die "missing prerequisite: $command"; done
# Install interpreter prerequisites before acquiring the shared setup lock.
if [[ "${WORKSTATION_BLOOD_SETUP_LOCK:-}" != "$store" ]] || ! python3 -I "$root/environments/blood_runtime.py" --verify-setup-lock "$store" "${WORKSTATION_BLOOD_SETUP_LOCK_FD:-}" >/dev/null 2>&1; then
  exec python3 -I "$root/environments/blood_runtime.py" --setup-lock "$store" "$root/environments/setup.sh" "${original_args[@]}"
fi

work=$(mktemp -d "$store/.headless.XXXXXXXX"); trap 'rm -rf -- "$work"' EXIT
fetch(){ local url=$1 sha=$2; curl -q -fLsS --retry 3 --proto '=https' --proto-redir '=https' "$url" -o "$work/archive"; (cd "$work" && printf '%s  archive\n' "$sha" | shasum -a 256 -c -); }
install_archive(){ local name=$1 url=$2 hash=$3 strip=$4; [[ ! -L "$store/$name" ]] || die "redirected runtime: $name"; if [[ ! -d "$store/$name" ]]; then fetch "$url" "$hash"; mkdir -- "$work/$name"; tar -xzf "$work/archive" --strip-components="$strip" -C "$work/$name"; mv -T -- "$work/$name" "$store/$name"; fi; }
# Upgrade only a byte-for-byte recognized previous release; preserve unknown
# directories, files, and symlinks. The destination path itself stays stable.
[[ ! -L "$store/blood" ]] || die 'redirected blood runtime'
compiler_dir="$store/blood"
pending_previous=""
if [[ -e "$store/blood" ]] && [[ $("$store/blood/blood" --version 2>/dev/null || :) != 'blood 0.0.28 '* ]]; then
  [[ -d "$store/blood" && ! -L "$store/blood/blood" ]] || die 'unrecognized Blood runtime; preserving it'
  previous=$("$store/blood/blood" --version | awk '{print $2}')
  [[ "$previous" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die 'unrecognized Blood version'
  # History is tracked release metadata, not a mutable upstream lookup.
  previous_hash=$(awk -v name="blood-$previous-linux-x86_64.tar.gz" '$2 == name {print $1}' "$root/core/BLOOD_HISTORY_SHA256SUMS")
  [[ "$previous_hash" =~ ^[0-9a-f]{64}$ ]] || die 'unknown previous Blood release; preserving it'
  python3 - "$previous" 0.0.28 <<'PYTHON'
import sys
assert tuple(map(int,sys.argv[1].split("."))) < tuple(map(int,sys.argv[2].split("."))), "refuse downgrade"
PYTHON
  fetch "https://github.com/anomalyco/blood/releases/download/v$previous/blood-$previous-linux-x86_64.tar.gz" "$previous_hash"
  mkdir "$work/old-reference"; tar -xzf "$work/archive" -C "$work/old-reference"
  [[ -z $(find "$store/blood" -type l -print -quit) ]] && diff -qr "$store/blood" "$work/old-reference" >/dev/null || die 'Blood runtime differs from the previous release; preserving it'
  fetch https://github.com/anomalyco/blood/releases/download/v0.0.28/blood-0.0.28-linux-x86_64.tar.gz 6722f48ec0407017595c0539682077132385607710f1657e3766884a6483365b
  mkdir "$work/blood"; tar -xzf "$work/archive" -C "$work/blood"
  [[ $( "$work/blood/blood" --version ) == 'blood 0.0.28 '* ]] || die 'unexpected Blood version in verified archive'
  [[ ! -L "$store/blood" && -z $(find "$store/blood" -type l -print -quit) ]] && diff -qr "$store/blood" "$work/old-reference" >/dev/null || die 'Blood runtime changed during upgrade'
  # Keep current compiler/skill active until new native builds have passed.
  compiler_dir="$work/blood"
  pending_previous="$previous"
else
  install_archive blood https://github.com/anomalyco/blood/releases/download/v0.0.28/blood-0.0.28-linux-x86_64.tar.gz 6722f48ec0407017595c0539682077132385607710f1657e3766884a6483365b 0
fi
[[ ! -L "$store/thorn" ]] || die 'redirected thorn runtime'
if [[ ! -d "$store/thorn" ]]; then fetch https://github.com/anomalyco/thorn/releases/download/v0.3.12/thorn-linux-x64 1e649a819ae299f69cac0bd3bbdff0af6b02d38dd8f34481c8883407724870cd; mkdir "$work/thorn"; chmod 755 "$work/archive"; mv "$work/archive" "$work/thorn/thorn"; mv -T "$work/thorn" "$store/thorn"; fi
install_archive casket https://github.com/anomalyco/casket/releases/download/v0.1.0/casket-0.1.0-linux-x64.tar.gz e516ec7fc9d4675de8ebc45266118bdedaaf3a9a6165f8f57dcf52bb4039727b 0
export PATH="$compiler_dir:$store/thorn:$store/casket:$root/.build/blood-bin:$dest:$PATH"
[[ $(blood --version) == 'blood 0.0.28 '* ]] || die 'blood pin mismatch'
[[ $(thorn --version) == 'thorn 0.3.12' ]] || die 'thorn pin mismatch'
[[ $(casket --version) == 'casket 0.1.0' ]] || die 'casket pin mismatch'
blood --version; thorn --version; sqlite3 --version
cd "$root"
bin/build-core
# Rebuild all utilities, not only if one is missing, on a partial previous install.
missing=no; for tool in blood-tools bgrep bfd bdu bjq bawk bdiff bsort bcsv btoml bpm bbat bfzf bsed bwc bmd bhash bbench bsqlite blood-sd blood-loc; do if [[ ! -x "$root/.build/blood-bin/$tool" ]] || ! "$root/.build/blood-bin/$tool" --version >/dev/null; then missing=yes; fi; done
[[ "$missing" == no && -f "$root/.build/blood-bin/.blood-version" && $(cat "$root/.build/blood-bin/.blood-version") == 0.0.28 ]] || bin/build-blood-tools
# Commit the compiler/skill activation only after the candidate native builds.
if [[ -n "$pending_previous" ]]; then
  [[ ! -L "$store/blood" && -z $(find "$store/blood" -type l -print -quit) ]] && diff -qr "$store/blood" "$work/old-reference" >/dev/null || die 'Blood runtime changed while candidate built'
  python3 -I "$root/environments/blood_runtime.py" "$store/blood" "$work/blood" "$pending_previous" 0.0.28 || die 'activation held; retained generation recovery slot'
  export PATH="$store/blood:$store/thorn:$store/casket:$root/.build/blood-bin:$dest:$PATH"
fi
# Safe persistent links, not shell startup edits. Do not replace user files.
link(){ local source=$1 target=$2; if [[ -L "$target" && $(readlink "$target") == "$source" ]]; then return; fi; if [[ -e "$target" || -L "$target" ]]; then printf 'Keeping existing %s\n' "$target"; return; fi; ln -s -- "$source" "$target"; }
for tool in blood blood-dev; do link "$store/blood/$tool" "$dest/$tool"; done
link "$store/thorn/thorn" "$dest/thorn"
# Casket release layout is checked during setup rather than assumed.
casket_path=$(find "$store/casket" -type f -name casket -perm -u+x -print -quit); [[ -n "$casket_path" ]] || die 'Casket executable absent from verified archive'; link "$casket_path" "$dest/casket"
for tool in blood-tools bgrep bfd bdu bjq bawk bdiff bsort bcsv btoml bpm bbat bfzf bsed bwc bmd bhash bbench bsqlite blood-sd blood-loc; do "$root/.build/blood-bin/$tool" --version >/dev/null; link "$root/.build/blood-bin/$tool" "$dest/$tool"; done
link "$root/bin/blood-toolchain" "$dest/blood-toolchain"
link "$root/bin/blood-reconcile" "$dest/blood-reconcile"; link "$root/bin/blood-project-candidate" "$dest/blood-project-candidate"
if [[ "$profile" == agent ]]; then
  safe_dir "$HOME/.agents"; safe_dir "$HOME/.agents/skills"
  [[ -f "$store/blood/share/skill/SKILL.md" && $(cat "$store/blood/share/skill/.version") == 0.0.28 ]] || die 'verified compiler skill absent or mismatched'
  link "$store/blood/share/skill" "$HOME/.agents/skills/blood"
  [[ "$(readlink "$HOME/.agents/skills/blood" || true)" == "$store/blood/share/skill" ]] || printf 'Existing Blood skill preserved; compare its version before using it.\n'
  if ! bin/blood-reconcile --refresh; then printf "Official Blood release check unavailable; use the pinned compiler and its shipped skill.\n"; fi
fi
bash "$root/environments/verify.sh" "$profile"
printf 'Ready. In a new shell: export PATH="$HOME/.local/bin:$PATH"\n'
