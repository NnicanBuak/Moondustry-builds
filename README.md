# Voxel Industry — Official Builds

This repository distributes the official compiled game builds. Download archives from the [Releases](https://github.com/NnicanBuak/voxel-industry-builds/releases) page.

The game is proprietary. Source code is not included. Please share official release links rather than re-uploading builds. See [LICENSE.txt](LICENSE.txt).

## Release automation

Maintainers manually dispatch **Publish official builds** on the default branch with a version tag and the exact current private source revision. Standard hosted Windows, Linux and macOS runners compile in temporary checkouts; source, raw compiler logs, caches and debug symbols are never uploaded. The publish job independently verifies the three release archives and checksums, refuses existing version tags/releases and publishes only the six verified files. Debug packages remain private. All compiler output is suppressed on the public workflow; a failing build reports only the safe stage and exit status.
