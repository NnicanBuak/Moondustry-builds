import hashlib
import io
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile
import pipeline as p


class PublicArtifacts(unittest.TestCase):
    def package(self, root, platform, extra=None, profile=b"release\n"):
        runtime, _, suffix = p.PLATFORMS[platform]
        prefix = f"moondustry-{platform}/"
        executable = "moondustry.exe" if platform.startswith("windows") else "moondustry"
        files = {prefix + executable: b"test executable", prefix + runtime: b"fixture-runtime", prefix + "ThirdPartySoftwareNotice.txt": b"notice", prefix + "build-profile.txt": profile, prefix + "LICENSE.txt": (p.ROOT / "LICENSE.txt").read_bytes(), prefix + "assets/materials.ron": b"data"}
        if extra: files[prefix + extra] = b"private fixture"
        archive = root / f"moondustry-{platform}{suffix}"
        if suffix == ".zip":
            with zipfile.ZipFile(archive, "w") as z:
                for name, data in files.items(): z.writestr(name, data)
        else:
            with tarfile.open(archive, "w:gz") as t:
                for name, data in files.items():
                    member = tarfile.TarInfo(name); member.size = len(data); t.addfile(member, io.BytesIO(data))
        checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
        archive.with_name(archive.name + ".sha256").write_text(f"{checksum}  {archive.name}\n", encoding="ascii")
        return archive

    def test_exact_release_allowlist_and_checksum(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for platform, (runtime, _, suffix) in p.PLATFORMS.copy().items():
                with patch.dict(p.PLATFORMS, {platform: (runtime, hashlib.sha256(b"fixture-runtime").hexdigest(), suffix)}):
                    archive = self.package(root, platform)
                    self.assertEqual(len(p.public_archive(archive, platform)), 2)
                    for extra in ["source.rs", "logs/game.log", "voxel_industry.pdb", "../private.txt"]:
                        with self.assertRaises(ValueError): p.public_archive(self.package(root, platform, extra), platform)
                    with self.assertRaises(ValueError): p.public_archive(self.package(root, platform, profile=b"debug\n"), platform)
                    archive = self.package(root, platform)
                    archive.with_name(archive.name + ".sha256").write_text("bad", encoding="ascii")
                    with self.assertRaises(ValueError): p.public_archive(archive, platform)

    def test_debug_profile_separate_and_no_symbols(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            platform = "windows-x64"
            runtime, _, suffix = p.PLATFORMS[platform]
            with patch.dict(p.PLATFORMS, {platform: (runtime, hashlib.sha256(b"fixture-runtime").hexdigest(), suffix)}):
                archive = self.package(root, platform, profile=b"debug\n")
                self.assertEqual(len(p.public_archive(archive, platform, "debug")), 2)
                with self.assertRaises(ValueError): p.public_archive(archive, platform, "release")
                with self.assertRaises(ValueError): p.public_archive(self.package(root, platform, "moondustry.pdb", profile=b"debug\n"), platform, "debug")
        self.assertEqual(p.publication_tag("v0.6.14", "debug"), "v0.6.14-debug")
        self.assertEqual(p.publication_tag("v0.6.14", "release"), "v0.6.14")
        with patch.object(p, "api", side_effect=[b"v0.6.14\n", b"[]", b"[]"]):
            p.check_version("test", p.PUBLIC, "v0.6.14-debug")
        with patch.object(p, "api", return_value=b"v0.6.14-debug\n"):
            with self.assertRaises(ValueError): p.check_version("test", p.PUBLIC, "v0.6.14-debug")

    def test_seal_requires_password_and_rejects_plaintext_or_wrong_password(self):
        password = "test-password-fixture-only-1234567"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            platform = "windows-x64"
            runtime, _, suffix = p.PLATFORMS[platform]
            with patch.dict(p.PLATFORMS, {platform: (runtime, hashlib.sha256(b"fixture-runtime").hexdigest(), suffix)}):
                archive = self.package(root, platform, profile=b"debug\n")
                out = root / "sealed"
                out.mkdir()
                sealed, sha = p.seal_archive(archive, platform, "debug", out, password)
                self.assertEqual({x.name for x in out.iterdir()}, {sealed.name, sha.name})
                self.assertEqual(p.check_sealed(sealed, platform, "debug", password), (sealed, sha))
                with self.assertRaises(ValueError):
                    p.check_sealed(sealed, platform, "debug", "incorrect-fixture-password-123456")
                with self.assertRaises(ValueError):
                    p.check_sealed(sealed, platform, "release", password)
                with self.assertRaises(ValueError):
                    p.check_sealed(archive, platform, "debug", password)
                sha.write_text("bad", encoding="ascii")
                with self.assertRaises(ValueError):
                    p.check_sealed(sealed, platform, "debug", password)
        with patch.dict(p.os.environ, {"MOONDUSTRY_BUILD_PASSWORD": ""}):
            with self.assertRaises(ValueError): p.archive_password()

    def test_every_platform_seals_inner_package_intact(self):
        password = "test-password-fixture-only-1234567"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for platform, (runtime, _, suffix) in p.PLATFORMS.copy().items():
                with patch.dict(p.PLATFORMS, {platform: (runtime, hashlib.sha256(b"fixture-runtime").hexdigest(), suffix)}):
                    for profile in ("debug", "release"):
                        directory = root / platform / profile
                        directory.mkdir(parents=True)
                        inner = self.package(directory, platform, profile=(profile + "\n").encode())
                        out = directory / "out"
                        out.mkdir()
                        sealed, sha = p.seal_archive(inner, platform, profile, out, password)
                        self.assertEqual({x.name for x in out.iterdir()}, {sealed.name, sha.name})

    def test_user_selected_password_with_spaces_punctuation_and_unicode(self):
        password = "Fixture test пароль! 123"
        with patch.dict(p.os.environ, {"MOONDUSTRY_BUILD_PASSWORD": password}):
            self.assertEqual(p.archive_password(), password)
        for invalid in ("", "short", " spaces on ends ", "contains\nnewline1"):
            with patch.dict(p.os.environ, {"MOONDUSTRY_BUILD_PASSWORD": invalid}):
                with self.assertRaises(ValueError): p.archive_password()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            platform = "windows-x64"
            runtime, _, suffix = p.PLATFORMS[platform]
            with patch.dict(p.PLATFORMS, {platform: (runtime, hashlib.sha256(b"fixture-runtime").hexdigest(), suffix)}):
                inner = self.package(root, platform, profile=b"debug\n")
                out = root / "sealed"
                out.mkdir()
                p.seal_archive(inner, platform, "debug", out, password)

    def test_both_version_aliases_block_publication(self):
        for existing in [b"v0.6.13\n", b"0.6.13\n"]:
            with patch.object(p, "api", return_value=existing):
                with self.assertRaises(ValueError): p.check_version("test", p.PUBLIC, "v0.6.13")
        for alias in ("v0.6.13", "0.6.13", "v0.6.13-release", "0.6.13-release"):
            with patch.object(p, "api", side_effect=[b"", b"[]", b"[]", b"[]", b"[]"]) as api:
                p.check_version("test", p.PUBLIC, "v0.6.13")
                self.assertTrue(any(f"tags/{alias}" in call.args[1] for call in api.call_args_list))


if __name__ == "__main__": unittest.main()
