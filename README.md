# Blood toolchain

Compare the current stable Blood release with a compiler, its matching agent skill and a project's committed toolchain pin. Build the upstream CLI utilities, or prepare a migration patch in an isolated Linux environment. No desktop service, launcher or dotfiles checkout is required.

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

Preview is the default. Installation reuses a matching `blood` or downloads a checksum-verified compiler for the build only. It builds the report formatter in `.build/` and links `blood-reconcile`, `blood-project-candidate` and `blood-toolchain` into `~/.local/bin`. Keep the checkout in place. It leaves shell files and installed compilers alone. A conflicting command stops installation before a build.

- `blood-reconcile --preview` fetches upstream release metadata and compares it with the local pin, active compiler and skill. An unverified lookup returns a nonzero status.
- `blood-reconcile --refresh` writes a managed, private `~/.local/share/workstation/BLOOD_CONTEXT.md`. An unrelated file is preserved. Existing workstation installations use this path.
- `blood-reconcile --project "$PWD"` reads committed root manifests and optional `.blood-version` metadata on admitted Linux checkouts. A missing or contradictory pin remains unknown. macOS project inspection is held to avoid cloud hydration.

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
