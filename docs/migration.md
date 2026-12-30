# Review a compiler migration

Treat release discovery and compiler activation as separate operations.
`blood-reconcile --preview` validates stable release metadata, archive checksums
and the exact tag revision. `--refresh` writes selected version facts into
a private report. It never installs a compiler or copies upstream instructions.

A committed `package.blood` or `workspace.blood` toolchain is the native pin.
A `.blood-version` file can identify a custom wrapper. Check the project's
build scripts and CI independently. Keep using its matching compiler skill
until the proposed revision passes the project's own tests.

For an explicit native-pinned project on a cloud/CI machine, prepare a candidate:

```sh
blood-project-candidate --project /path/to/project \
  --archive /path/to/blood-VERSION-linux-x86_64.tar.gz \
  --scratch /private/scratch \
  --output /private/scratch/project-upgrade.patch
```

The adapter verifies the release archive, clones only dev into a disposable
HOME, strips inherited credentials, previews the official rewrite, applies it,
runs native check/lint/test offline inside a mandatory Bubblewrap filesystem and network sandbox, and writes a bounded reviewed patch. Unsupported sandbox hosts fail closed. A synthetic confinement probe must prove the host sentinel, credentials environment, host loopback and read-only Git/compiler mounts are isolated. The adapter bounds output, patch size and process time, but is not an aggregate disk quota; choose a disposable runner with adequate external capacity.
Projects with custom wrappers or uncached dependencies are held for their own
migration recipes. No push or deployment occurs here. A successful native gate
still requires the project's real browser, WASM, integration or application
tests before review and squash-merge. Put those gates in project CI.
Recheck from the exact dev base if it advances.

For this repository, run `python3 environments/refresh_blood_pin.py` only
in a disposable clone. It edits the pins, build recipes and digest history
in place. Inspect `git diff --check` and the full patch. Retain the predecessor
checksums so the installer can recognize an already deployed generation.

The compatibility workflow tests the candidate with the pinned compiler and
utility source, prepares a synthetic isolated project upgrade, installs both
Linux profiles in a clean HOME and verifies the macOS Thorn build. A separate
write job checks the file allowlist and `dev` base before proposing a PR.
If a compatibility or sandbox gate fails, preserve the failed evidence and
keep the current pin. Never relax the sandbox on a developer host to make
a test pass.
