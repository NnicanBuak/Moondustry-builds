# Moondustry — Official Builds

This is the public repository for compiled versions of Moondustry. All public in-development (InDev) builds will be archived here. Alpha and beta versions may also be published here as development progresses.

Download available builds and their SHA-256 checksums from [Releases](https://github.com/NnicanBuak/Moondustry-builds/releases). New InDev builds are AES-256 encrypted `.7z` packages. Obtain the password from the authorized Discord tester channel (it is not stored here), verify the outer SHA-256, open the `.7z` with 7-Zip or a compatible tool, and extract the original platform package inside. Older builds may be unencrypted. InDev builds are experimental and may contain bugs, incomplete features, and breaking changes.

The game is proprietary. Source code is not included. Please share official release links rather than re-uploading builds. See [LICENSE.txt](LICENSE.txt).

## Release automation

Maintainers request debug or release builds using **Publish official builds**, with a version tag and the exact private source revision. Standard hosted Windows, Linux and macOS runners compile in temporary checkouts; source, raw compiler logs, caches and debug-symbol files are never uploaded. Both build profiles use validated shader artifacts without the original WGSL text. Each runner verifies the original package, checks the exact archived executable before sealing, then encrypts it with AES-256 and encrypted file names before uploading any artifact. Failed protection checks prevent publication. The publish job independently verifies the three encrypted archives, including their SHA-256 checksums and decrypted inner package allowlists, refuses existing version tags/releases, and publishes only the six verified encrypted files/checksums. The password is supplied only to the encryption and verification steps via an Actions secret, not to the compiler. Debug builds are published as prereleases. Compiler output is suppressed on the public workflow; a failing build reports only the safe stage and exit status.
