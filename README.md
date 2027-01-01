# Blood toolchain

Compare the current stable Blood release with a compiler, its matching agent skill and a project's committed toolchain pin. Build the upstream CLI utilities, or prepare a migration patch in an isolated Linux environment. No desktop service, launcher or dotfiles checkout is required.

A trusted [native package](#install-a-native-package) can install the reporter and utilities without a compiler.

## Install the reporter

Use an ordinary user account on Apple Silicon macOS or glibc Linux (x86-64 or ARM64). You need Git, Zsh, Bash, Python 3.11+, curl, tar, `sha256sum` or `shasum`, Clang 16+ and a C toolchain. The repository pin is **0.0.28**.

```sh
git clone https://github.com/jonkpub/blood-toolchain.git
cd blood-toolchain
bin/install
bin/install --apply
export PATH="$HOME/.local/bin:$PATH"
blood-reconcile --preview
```

Preview is the default. Installation reuses a matching `blood` or extracts a verified release for the build. It builds the report formatter in `.build/` and links `blood-reconcile`, `blood-project-candidate` and `blood-toolchain` into `~/.local/bin`. Keep the checkout in place. It leaves shell files and installed compilers alone. A conflicting command stops installation before a build.

- `blood-reconcile --preview` fetches upstream release metadata and compares it with the local pin, active compiler and skill. An unverified lookup returns a nonzero status.
- `blood-reconcile --refresh` writes a managed, private `~/.local/share/workstation/BLOOD_CONTEXT.md`. An unrelated file is preserved. Existing workstation installations use this path.
- `blood-reconcile --project "$PWD"` reads committed root manifests and optional `.blood-version` metadata on admitted Linux checkouts. A missing or contradictory pin remains unknown. macOS project inspection is held to avoid cloud hydration.

## Resolve an already admitted shared compiler (opt-in, read-only)

The experimental resolver is separate from the legacy installer. It supports
Linux x86-64 glibc only and requires an **already initialized, reviewed
schema-2 shared storage authority** under
`$HOME/.local/opt/workstation`, including the exact compiler admission
ledger and installed tree. Existing setup does not initialize this
authority. Do not create a marker or ledger manually to bypass admission.

```sh
blood-toolchain --resolve-managed --version 0.0.28 --archive /private/blood-0.0.28-linux-x86_64.tar.gz
bin/with-blood --managed --version 0.0.28 --archive /private/blood-0.0.28-linux-x86_64.tar.gz
```

Both commands have identical, resolver-only behavior: they output one
JSON observation (schema 1), with version/platform, archive and manifest
SHA-256, exact compiler, version-matched std-store and shipped skill paths,
and `execution_lease: false`. They do **not** execute a command, create an
authority, install or download anything, or change global PATH, skills,
services, caches or generations. Extra arguments are rejected; managed
failure never falls back to the default PATH or downloader. The existing
non-managed wrapper and profile installer are unchanged.

Supply the exact independently authenticated official release archive,
outside the managed compiler tree. It must match the reviewed provider's
`core/SHA256SUMS` pin. The resolver re-derives its full bounded normalized
manifest, compares the admission ledger and the installed bytes/modes,
and verifies the private root/lock, boot/mount identity and packaged skill
under a cooperating shared lock. Unknown files are not read. A failed
identity, unexpected file, nested mount, interrupted compiler stage,
unavailable lock, unknown pin or mismatched receipt holds the request.
No archive is copied or retained by the resolver; absent a trusted local
archive, it holds instead of trusting a mutable manifest or fetching one.

The result is a **point-in-time observation**, not a process-lifetime
lease, hard cache quota, or security boundary against hostile same-UID
code. The shared lock is released before the result is returned. A caller
must not treat it as permission to launch long-lived builds or services
until the shared governor and launch lease are integrated. The standalone
workstation should consume this provider protocol rather than duplicate
archive validation or install another compiler. Darwin/ARM64, managed
activation/recovery, and current installed-service migration remain held.

## Run with a verified existing compiler on Apple Silicon

For a foreground build, pass a **local official archive** and an existing
external compiler tree. The version and archive must match `core/SHA256SUMS`
and the project's pin. The wrapper never installs, extracts, downloads or
changes the compiler. There is no fallback to PATH on verification failure.

```sh
bin/with-blood --verified --version 0.0.28 \
  --archive "$archives/blood-0.0.28-macos-arm64.tar.gz" \
  --toolchain "$HOME/.blood/toolchains/v0.0.28" -- bin/build-core
```

Use absolute, canonical, owner-controlled paths on local APFS. The resolver
reuses the archive verifier above, checking every installed file, the paired
std-store, and the shipped skill. It accepts the normalized release modes
or their owner-read-only forms. It holds a shared `flock` on the compiler
directory across the command, exports the exact compiler first on PATH,
sets `BLOOD_TOOLCHAIN=local` and the matching `BLOOD_STD_STORE`, and checks
the contents and file identities again on return. A producer replacing
this tree must take an exclusive lock on the same directory first. Use a
read-only tree when possible. Noncooperating writers can still race a
command; a failed postcheck invalidates the result. Keep the prior compiler
and archive for rollback. No managed generation is admitted or activated.

Repeated launches can skip decompression with an optional private index.
For the macOS arm64 0.0.28 archive, generate it once in a **new** private
directory outside the compiler tree. Both paths must be absolute.

```sh
archive="$archives/blood-0.0.28-macos-arm64.tar.gz"
index_dir=$(mktemp -d "$archives/index.XXXXXXXX") || exit 1
(umask 077; bin/with-blood --verified --version 0.0.28 --archive "$archive" \
  --print-index > "$index_dir/manifest.json") || exit 1
bin/with-blood --verified --version 0.0.28 --archive "$archive" \
  --index "$index_dir/manifest.json" --toolchain "$HOME/.blood/toolchains/v0.0.28" \
  -- bin/build-core
```

`--print-index` reads the full pinned archive, prints canonical JSON and
exits. `--index` still hashes the archive, checks a separate provider pin
for the exact index bytes, and verifies the complete compiler tree before
and after execution. An invalid index or missing index pin stops the
launch. Omit `--index` to use full archive expansion, including on new
releases until their index digests are reviewed.

For memory admission, queueing and disposable caches, prefix the entire
command with a compatible Workstation `workspace run --` invocation. For a
synthetic HOME resolve the absolute archive and toolchain arguments in the
calling shell first. The compiler wrapper itself grants no memory budget,
does not create a second scheduler, and makes no claim about detached
descendants. `--managed` remains the read-only Linux query described above.

## Add the utilities

```sh
bin/install --tools
bin/install --tools --apply
export PATH="$HOME/.local/bin:$PATH"
blood-toolchain --report
bash environments/verify-blood-cli.sh
```

The build checks the upstream release commit, exports only the selected packages and tests them before activating the binaries. `BLOOD_SOURCE` can point at a local Git checkout containing the matching release at HEAD. `bin/build-blood-tools --stack` is the optional Thorn build with the pinned compiler available.

The 21 commands are `blood-tools`, `bgrep`, `bfd`, `bdu`, `bjq`, `bawk`, `bdiff`, `bsort`, `bcsv`, `btoml`, `bpm`, `bbat`, `bfzf`, `bsed`, `bwc`, `bmd`, `bhash`, `bbench`, `bsqlite`, `blood-sd` and `blood-loc`. Use the system checksum tools for release verification. For interactive Bash or Zsh, source `shell/blood.sh` with the absolute `shell` directory as its first argument. Only seven aliases are considered and each requires a functional check. `BLOOD_SHIM_OFF=1` disables them.

To remove these command links, preview `bin/install --tools --unlink`, then add `--apply`. Without `--tools`, only the reporter commands are selected. Unlinking preserves build outputs, reports and compiler generations.

## After an edit

Run `bin/with-blood bin/build-core` for reporter changes. Leave the utilities
alone unless their own inputs changed. `bin/build-blood-tools` checks the
release pin, compiler, platform, recipe and each installed binary. It reuses
a matching set after running the CLI checks. A missing or damaged host-built
tool is rebuilt individually. The Thorn recipe builds all tools together on
Apple Silicon or Linux x86-64. `--force` or a `BLOOD_STD_STORE` override
requests a fresh set. A failed compile or smoke test leaves existing tools
in place.

When the pinned compiler is missing from PATH, the build shares a release
archive in `${XDG_CACHE_HOME:-$HOME/.cache}/jonkpub/blood` with Workstation.
Each extraction checks a private copy against `core/SHA256SUMS`. Use
`bin/with-blood --fetch bin/build-core` for an isolated download. If the
cached file fails verification, inspect it before removing that archive.

## Install a native package

Download one `blood-toolchain-<target>` artifact from a **successful, trusted**
[compatibility run](https://github.com/jonkpub/blood-toolchain/actions/workflows/blood-release-pin.yml).
Full runs on committed pins build `macos-arm64`, `linux-x86_64` and `linux-arm64`.
Reporter-only pull requests use the Linux reporter checks. CI artifacts expire
after 14 days. Confirm the repository, workflow and revision first. These
unsigned archives include the source, reporter, 21 utilities and notices.
Keep normal OS security checks enabled. An adjacent checksum detects copying
errors; verify the digest independently for third-party transfers.

Unzip one artifact into an empty, user-owned local directory. From there:

```sh
(
  set -eu
  set -- blood-toolchain-*.tar.gz
  test "$#" -eq 1
  if command -v sha256sum >/dev/null; then
    sha256sum -c "$1.sha256"
  else
    shasum -a 256 -c "$1.sha256"
  fi
  tar -xzf "$1"
  cd "${1%.tar.gz}"
  bin/install --prebuilt --tools
)
```

Review `.build/release.json` and run `bin/install --prebuilt --tools --apply`
inside the extracted directory. Omit `--tools` for the reporter alone.
The installer checks architecture, minimum macOS or glibc version and all
program digests. It smoke-tests the chosen commands before linking them.
Keep the directory in place. This path needs the usual runtime dependencies
and no compiler. It leaves the active compiler, skill and shell settings
alone. To switch versions, keep both directories, unlink the active version
as above and run the other installer. Reverse those steps to roll back.

## Provision a Linux build environment

`bash environments/setup.sh headless` previews the full x86-64 glibc installation. Add `--apply` to provision prerequisites through a supported package manager if needed, install verified Blood, Thorn and Casket builds, and link the utilities. `--skip-packages` requires prerequisites to be present. `agent` also links the exact compiler skill under `~/.agents/skills/blood` and refreshes the release report. Verify with `bash environments/verify.sh headless` or `bash environments/verify.sh agent`.

These profiles use `.build/runtime`. The compiler skill and compiler change together after the build gates. The previous generation is retained at `.build/runtime/blood-previous.VERSION`. Preserve that directory, the checkout and its release metadata if a transition fails. Stop all setup jobs before recovery. To return to a known version, use an isolated checkout of the previous pin and verify it before switching your PATH. The command-link removal above does not remove the headless compiler, Thorn, Casket or agent skill links.

## Migration and tests

The [migration guide](docs/migration.md) describes the sandbox, exact release checks and review workflow. To verify locally:

```sh
bin/with-blood bin/build-core
python3 -m unittest discover -s environments
```

The CI workflow exercises real clean-home, sandbox and macOS Thorn builds. Its manual dispatch defaults to validation. On `main`, clearing `validate_only` enables proposals against `dev` after all gates. The optional scheduled check requires the repository variable `BLOOD_PIN_REFRESH=true` and permission to create PRs. It never merges a candidate.

[MIT license](LICENSE) · [Source and dependencies](NOTICE.md)
