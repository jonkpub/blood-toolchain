# Source and dependencies

The release renderer, installers, migration tools and tests were separated from
[jonkpub/dotfiles](https://github.com/jonkpub/dotfiles/tree/8e972ed7a0df365ea6b6d3de6f0eae21ab5a288e).
Original contributions are [MIT licensed](LICENSE).

[Blood](https://github.com/anomalyco/blood) supplies the compiler, its versioned skill
and the CLI utility sources. The full Linux profile also downloads
[Thorn](https://github.com/anomalyco/thorn) and [Casket](https://github.com/anomalyco/casket).
Debian system packages referenced by the build recipes retain their respective licenses.
The Git checkout contains the build recipes. Native packages also include the
compiled utilities and the selected release's notices under `.build/blood-notices/`.
Keep those notices with redistributed builds.
