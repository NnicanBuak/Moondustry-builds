# Moondustry — Official Builds

This is the public repository for compiled versions of Moondustry. All public in-development (InDev) builds will be archived here. Alpha and beta versions may also be published here as development progresses.

Download available builds and their SHA-256 checksums from [Releases](https://github.com/NnicanBuak/Moondustry-builds/releases). InDev builds are experimental and may contain bugs, incomplete features, and breaking changes.

The game is proprietary. Source code is not included. Please share official release links rather than re-uploading builds. See [LICENSE.txt](LICENSE.txt).

## Release automation

Maintainers request debug or release builds using **Publish official builds**, with a version tag and the exact private source revision. Standard hosted Windows, Linux and macOS runners compile in temporary checkouts; source, raw compiler logs, caches and debug-symbol files are never uploaded. The publish job verifies the three platform archives and their SHA-256 checksums, refuses existing version tags/releases, and publishes only the six verified files. Debug builds are published as prereleases. Compiler output is suppressed on the public workflow; a failing build reports only the safe stage and exit status.
