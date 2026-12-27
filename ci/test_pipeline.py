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
        prefix = f"voxel-industry-{platform}/"
        executable = "voxel-industry.exe" if platform.startswith("windows") else "voxel-industry"
        files = {prefix + executable: b"test executable", prefix + runtime: b"fixture-runtime", prefix + "ThirdPartySoftwareNotice.txt": b"notice", prefix + "build-profile.txt": profile, prefix + "LICENSE.txt": (p.ROOT / "LICENSE.txt").read_bytes(), prefix + "assets/materials.ron": b"data"}
        if extra: files[prefix + extra] = b"private fixture"
        archive = root / f"voxel-industry-{platform}{suffix}"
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

    def test_both_version_aliases_block_publication(self):
        for existing in [b"v0.6.13\n", b"0.6.13\n"]:
            with patch.object(p, "api", return_value=existing):
                with self.assertRaises(ValueError): p.check_version("test", p.PUBLIC, "v0.6.13")
        for alias in ("v0.6.13", "0.6.13"):
            with patch.object(p, "api", side_effect=[b"", b"[]", b"[]"]) as api:
                p.check_version("test", p.PUBLIC, "v0.6.13")
                self.assertTrue(any(f"tags/{alias}" in call.args[1] for call in api.call_args_list))


if __name__ == "__main__": unittest.main()
