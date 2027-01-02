import base64
import hashlib
import contextlib
import json
import io
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch, Mock
import zipfile
import pipeline as p


class PublicArtifacts(unittest.TestCase):
    CHANGELOG = "- Добавлен формовщик рельефа.\n- Исправлено строительство в пещерах."

    def package(self, root, platform, extra=None, profile=b"release\n", executable_data=b"test executable", include_font_license=True):
        runtime, _, suffix = p.PLATFORMS[platform]
        prefix = f"moondustry-{platform}/"
        executable = "moondustry.exe" if platform.startswith("windows") else "moondustry"
        files = {prefix + executable: executable_data, prefix + runtime: b"fixture-runtime", prefix + "ThirdPartySoftwareNotice.txt": b"notice", prefix + "build-profile.txt": profile, prefix + "LICENSE.txt": (p.ROOT / "LICENSE.txt").read_bytes(), prefix + "assets/materials.ron": b"data"}
        if include_font_license: files[prefix + "assets/Exo2-OFL.txt"] = b"font license fixture"
        if extra: files[prefix + extra] = b"private fixture"
        archive = root / f"moondustry-{platform}{suffix}"
        if suffix == ".zip":
            with zipfile.ZipFile(archive, "w") as z:
                for name, data in files.items(): z.writestr(name, data)
        else:
            with tarfile.open(archive, "w:gz") as t:
                for name, data in files.items():
                    member = tarfile.TarInfo(name); member.size = len(data); member.mode = 0o755 if name.endswith("/moondustry") else 0o644; t.addfile(member, io.BytesIO(data))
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
                    with self.assertRaisesRegex(p.PipelineError, "Unexpected archive members"):
                        p.public_archive(self.package(root, platform, include_font_license=False), platform)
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

    def test_every_platform_seals_direct_files_intact(self):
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
                        unpacked = directory / "unpacked"
                        unpacked.mkdir()
                        p.seven_run(["x", "-y", "-o" + str(unpacked), str(sealed)], password)
                        self.assertEqual({f.relative_to(unpacked).as_posix() for f in unpacked.rglob("*") if f.is_file()},
                                         p.package_members(platform) | {p.file_manifest_name(platform)})
                        originals = directory / "originals"
                        originals.mkdir()
                        self.assertEqual(p.materialize_package(inner, platform, profile, originals),
                                         p.verify_distribution(unpacked, platform, profile, with_manifest=True))

    def test_independent_publish_rejects_nested_and_tampered_direct_archive(self):
        password = "test-password-fixture-only-1234567"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            platform = "windows-x64"
            runtime, _, suffix = p.PLATFORMS[platform]
            with patch.dict(p.PLATFORMS, {platform: (runtime, hashlib.sha256(b"fixture-runtime").hexdigest(), suffix)}):
                archive = self.package(root, platform, profile=b"debug\n")
                package_root = root / "unpacked"
                package_root.mkdir()
                hashes = p.materialize_package(archive, platform, "debug", package_root)
                manifest = p.file_manifest_name(platform)
                (package_root / manifest).write_bytes(p.file_manifest(hashes))
                def forged(stage, cwd, files):
                    out = root / stage
                    out.mkdir()
                    sealed = out / p.sealed_name(platform)
                    p.seven_run(["a", "-t7z", "-mhe=on", "-mx=0", str(sealed), *files], password, cwd=cwd)
                    sealed.with_name(sealed.name + ".sha256").write_text(f"{hashlib.sha256(sealed.read_bytes()).hexdigest()}  {sealed.name}\n", encoding="ascii")
                    return sealed
                nested = forged("old-nested", root, [archive.name, archive.name + ".sha256"])
                with self.assertRaisesRegex(p.PipelineError, "Unexpected encrypted archive members"):
                    p.check_sealed(nested, platform, "debug", password)
                material = package_root / f"moondustry-{platform}/assets/materials.ron"
                material.write_bytes(b"not the original data")
                corrupt = forged("tampered", package_root, [*sorted(hashes), manifest])
                with self.assertRaisesRegex(p.PipelineError, "Invalid decrypted file manifest"):
                    p.check_sealed(corrupt, platform, "debug", password)
                extra = package_root / "unexpected.txt"
                extra.write_bytes(b"private fixture")
                unexpected = forged("unexpected", package_root, [*sorted(hashes), manifest, extra.name])
                with self.assertRaisesRegex(p.PipelineError, "Unexpected encrypted archive members"):
                    p.check_sealed(unexpected, platform, "debug", password)
                # Even a recomputed valid manifest does not replace the publish job's
                # independent scan of the actual decrypted executable.
                extra.unlink()
                exe = package_root / f"moondustry-{platform}/moondustry.exe"
                exe.write_bytes(b"fixture-leak")
                hashes = {name: hashlib.sha256((package_root / name).read_bytes()).hexdigest() for name in hashes}
                (package_root / manifest).write_bytes(p.file_manifest(hashes))
                bad_shader = forged("bad-shader", package_root, [*sorted(hashes), manifest])
                source = root / "private-source"
                scanner = source / "scripts/check_shader_artifacts.py"
                scanner.parent.mkdir(parents=True)
                scanner.write_text("import sys\nfrom pathlib import Path\nsys.exit(1 if b'fixture-leak' in Path(sys.argv[1]).read_bytes() else 0)\n", encoding="utf-8")
                with self.assertRaisesRegex(p.PipelineError, "Protected shader artifact verification failed"):
                    p.check_sealed(bad_shader, platform, "debug", password, source=source)

    @unittest.skipIf(p.os.name == "nt", "POSIX permissions and symlinks require a native POSIX runner")
    def test_posix_permissions_and_link_rejection(self):
        password = "test-password-fixture-only-1234567"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            platform = "linux-x64"
            runtime, _, suffix = p.PLATFORMS[platform]
            with patch.dict(p.PLATFORMS, {platform: (runtime, hashlib.sha256(b"fixture-runtime").hexdigest(), suffix)}):
                archive = self.package(root, platform, profile=b"debug\n")
                directory = root / "package"
                directory.mkdir()
                hashes = p.materialize_package(archive, platform, "debug", directory)
                manifest = p.file_manifest_name(platform)
                (directory / manifest).write_bytes(p.file_manifest(hashes))
                exe = directory / f"moondustry-{platform}/moondustry"
                exe.chmod(0o644)
                def forged(stage, options=()):
                    out = root / stage
                    out.mkdir()
                    sealed = out / p.sealed_name(platform)
                    p.seven_run(["a", "-t7z", "-mhe=on", "-mx=0", *options, str(sealed), *sorted(hashes), manifest], password, cwd=directory)
                    sealed.with_name(sealed.name + ".sha256").write_text(f"{hashlib.sha256(sealed.read_bytes()).hexdigest()}  {sealed.name}\n", encoding="ascii")
                    return sealed
                with self.assertRaisesRegex(p.PipelineError, "Missing executable permission"):
                    p.check_sealed(forged("nonexec"), platform, "debug", password)
                exe.chmod(0o755)
                external = root / "outside.txt"
                external.write_bytes(b"data")
                material = directory / f"moondustry-{platform}/assets/materials.ron"
                material.unlink()
                material.symlink_to(external)
                # Every native extractor must reject an actual symlink before
                # hashing it. Some macOS 7-Zip builds dereference -snl links
                # instead of recording a symlink member; those archives must
                # still fail closed on the independently verified manifest.
                with self.assertRaisesRegex(p.PipelineError, "Non-regular decrypted member"):
                    p.verify_distribution(directory, platform, "debug", with_manifest=True)
                with self.assertRaisesRegex(p.PipelineError,
                        "^(Non-file encrypted member|Non-regular decrypted member|Invalid decrypted file manifest)$"):
                    p.check_sealed(forged("link", ["-snl"]), platform, "debug", password)
                self.assertEqual(external.read_bytes(), b"data")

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

    def test_public_build_requires_explicit_artifact_only_flag_in_both_profiles(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "private-source"
            source.mkdir()
            for profile in ("debug", "release"):
                env = {"RUNNER_TEMP": temp, "BUILD_PROFILE": profile, "DISCORD_WEBHOOK_URL": "fixture", **{key: "fixture" for key in p.EOS}}
                with (patch.dict(p.os.environ, env),
                      patch.object(p, "identity", return_value=("v1.2.3", "a" * 40)),
                      patch.object(p.subprocess, "run", return_value=p.subprocess.CompletedProcess([], 0, stdout=b"")) as run,
                      patch.object(p, "public_archive")):
                    p.build("windows-x64")
                    args = run.call_args.args[0]
                    self.assertNotIn("DISCORD_WEBHOOK_URL", run.call_args.kwargs["env"])
                    self.assertIn("--public", args)
                    self.assertIn("--artifact-only-shaders", args)
                    self.assertEqual("--debug" in args, profile == "debug")

    def test_seal_scans_actual_archive_executable_and_fails_closed_before_staging(self):
        # A synthetic verifier inspects the extracted exact executable; the real
        # private-source checker is used by CI. Exercise every packaging format.
        license_bytes = (p.ROOT / "LICENSE.txt").read_bytes()
        for platform, (runtime, _, suffix) in p.PLATFORMS.copy().items():
            with self.subTest(platform=platform), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                (root / "LICENSE.txt").write_bytes(license_bytes)
                source = root / "private-source"
                scanner = source / "scripts/check_shader_artifacts.py"
                scanner.parent.mkdir(parents=True)
                scanner.write_text(
                    "import os, sys\nfrom pathlib import Path\n"
                    "assert not any(k in os.environ for k in ('MOONDUSTRY_BUILD_PASSWORD', 'GH_TOKEN', 'SOURCE_READ_TOKEN', 'GITHUB_OUTPUT', 'VI_EOS_CLIENT_SECRET'))\n"
                    "sys.exit(1 if b'fixture-leak' in Path(sys.argv[1]).read_bytes() else 0)\n", encoding="utf-8")
                dist = source / "dist/v1.2.3-debug"
                dist.mkdir(parents=True)
                env = {"RUNNER_TEMP": temp, "BUILD_PROFILE": "debug", "MOONDUSTRY_BUILD_PASSWORD": "fixture-password-only", "GH_TOKEN": "fixture", "GITHUB_OUTPUT": "fixture", "SOURCE_READ_TOKEN": "fixture", "VI_EOS_CLIENT_SECRET": "fixture"}
                with (patch.object(p, "ROOT", root),
                      patch.dict(p.PLATFORMS, {platform: (runtime, hashlib.sha256(b"fixture-runtime").hexdigest(), suffix)}),
                      patch.dict(p.os.environ, env),
                      patch.object(p, "identity", return_value=("v1.2.3", "a" * 40))):
                    scanner_source = scanner.read_bytes()
                    good = self.package(dist, platform, profile=b"debug\n")
                    p.verify_archive_shaders(good, platform, source)
                    bad = self.package(dist, platform, profile=b"debug\n", executable_data=b"fixture-leak")
                    with patch.object(p, "seal_archive") as encrypt:
                        with self.assertRaisesRegex(p.PipelineError, "Protected shader artifact verification failed"):
                            p.seal(platform)
                        encrypt.assert_not_called()
                        self.assertFalse((root / "verified-artifact").exists())
                        scanner.unlink()
                        with self.assertRaisesRegex(p.PipelineError, "Missing required protected shader verifier"):
                            p.seal(platform)
                        encrypt.assert_not_called()
                        self.assertFalse((root / "verified-artifact").exists())
                    # Production stage succeeds only with the verified complete package.
                    scanner.write_bytes(scanner_source)
                    self.package(dist, platform, profile=b"debug\n")
                    p.seal(platform)
                    self.assertEqual({x.name for x in (root / "verified-artifact").iterdir()},
                                     {p.sealed_name(platform), p.sealed_name(platform) + ".sha256"})

    def test_one_release_short_password_exception_is_scoped(self):
        for tag, profile, accepted in (("v0.6.15", "debug", True), ("v0.6.15", "release", False), ("v0.6.16", "debug", False), ("v0.6.14", "debug", False)):
            with patch.dict(p.os.environ, {"RELEASE_TAG": tag, "BUILD_PROFILE": profile, "MOONDUSTRY_BUILD_PASSWORD": "fixture"}):
                if accepted:
                    self.assertEqual(p.archive_password(), "fixture")
                else:
                    with self.assertRaises(p.PipelineError): p.archive_password()
        with patch.dict(p.os.environ, {"RELEASE_TAG": "v0.6.15", "BUILD_PROFILE": "debug", "MOONDUSTRY_BUILD_PASSWORD": ""}):
            with self.assertRaises(p.PipelineError): p.archive_password()
        workflow = (p.ROOT / ".github/workflows/official-release.yml").read_text(encoding="utf-8")
        selector = "secrets[needs.request.outputs.tag == 'v0.6.15' && needs.request.outputs.profile == 'debug' && 'MOONDUSTRY_BUILD_PASSWORD_0615_DEBUG' || 'MOONDUSTRY_BUILD_PASSWORD']"
        self.assertEqual(workflow.count(selector), 4)

    def test_discord_notification_exact_password_and_version(self):
        url = "https://discord.com/api/webhooks/123456789012345678/fixture-token"
        password = "Fixture * @everyone \u043f\u0430\u0440\u043e\u043b\u044c!"
        for profile in ("debug", "release"):
            with (patch.dict(p.os.environ, {"BUILD_PROFILE": profile, "DISCORD_WEBHOOK_URL": url,
                                          "MOONDUSTRY_BUILD_PASSWORD": password}),
                  patch.object(p, "identity", return_value=("v1.2.3", "a" * 40)),
                  patch.object(p, "notes_path", return_value=Mock(read_text=Mock(return_value=self.CHANGELOG))),
                  patch.object(p.http.client, "HTTPSConnection") as connect,
                  contextlib.redirect_stdout(io.StringIO()) as output):
                conn = connect.return_value
                conn.getresponse.return_value = Mock(status=200, read=Mock(return_value=b'{"id":"123456789012345678"}'))
                p.notify_discord()
                connect.assert_called_once_with("discord.com", timeout=20)
                conn.request.assert_called_once()
                args, kwargs = conn.request.call_args
                self.assertEqual(args, ("POST", "/api/webhooks/123456789012345678/fixture-token?wait=true"))
                payload = json.loads(kwargs["body"])
                tag = "v1.2.3-debug" if profile == "debug" else "v1.2.3"
                self.assertIn(f"Скачать: https://github.com/{p.PUBLIC}/releases/tag/{tag}", payload["content"])
                self.assertIn("Пароль от архива:\n", payload["content"])
                self.assertNotIn("Download:", payload["content"])
                self.assertNotIn("Archive password", payload["content"])
                self.assertNotIn("AES-256", payload["content"])
                self.assertIn("```\n" + password + "\n```", payload["content"])
                self.assertTrue(payload["content"].endswith(self.CHANGELOG))
                self.assertTrue(payload["content"].startswith(f"@everyone\n**Moondustry {tag}**\n"))
                self.assertEqual(payload["allowed_mentions"], {"parse": ["everyone"]})
                self.assertNotIn(password, output.getvalue())
                self.assertNotIn(url, output.getvalue())
                conn.close.assert_called_once()
        self.assertIn(r"\@here", p.discord_message("v1.2.3", "test```@here", self.CHANGELOG)["content"])
        # A literal fence cannot close the message's password formatting.
        self.assertIn(r"\`\`\`", p.discord_message("v1.2.3", "test```password", self.CHANGELOG)["content"])

    def test_discord_notification_failures_are_safe_and_not_retried(self):
        secret = "fixture-password-only"
        base = "https://discord.com/api/webhooks/123456789012345678/fixture-token"
        env = {"BUILD_PROFILE":"release", "MOONDUSTRY_BUILD_PASSWORD":secret, "DISCORD_WEBHOOK_URL":base}
        with (patch.dict(p.os.environ, env), patch.object(p, "identity", return_value=("v1.2.3", "a" * 40)),
              patch.object(p, "notes_path", return_value=Mock(read_text=Mock(return_value=self.CHANGELOG))),
              patch.object(p.http.client, "HTTPSConnection") as connect):
            for url in ("", "http://discord.com/api/webhooks/123456789012345678/token", base + "/github", base.replace("discord.com", "discord.com.example"), base + "?wait=true"):
                with patch.dict(p.os.environ, {"DISCORD_WEBHOOK_URL": url}):
                    with self.assertRaisesRegex(p.PipelineError, "Missing or invalid Discord webhook secret"):
                        p.notify_discord()
            connect.assert_not_called()
            for status, body in ((302, b"redirect"), (404, secret.encode()), (200, b"invalid"), (200, b"{}")):
                connect.reset_mock()
                conn = connect.return_value
                conn.getresponse.return_value = Mock(status=status, read=Mock(return_value=body))
                with self.assertRaises(p.PipelineError) as error:
                    p.notify_discord()
                self.assertNotIn(secret, str(error.exception))
                self.assertNotIn(base, str(error.exception))
                conn.request.assert_called_once()
                conn.close.assert_called_once()
            connect.reset_mock()
            conn = connect.return_value
            conn.request.side_effect = OSError(secret + base)
            with self.assertRaisesRegex(p.PipelineError, "Discord notification not confirmed; release remains published") as error:
                p.notify_discord()
            self.assertNotIn(secret, str(error.exception))
            conn.request.assert_called_once()
            conn.close.assert_called_once()

    def test_exact_revision_changelog_and_validation(self):
        encoded = self.CHANGELOG.encode()
        fixture = {"type":"file", "encoding":"base64", "size":len(encoded), "content":base64.b64encode(encoded).decode()}
        with patch.object(p, "api", return_value=json.dumps(fixture).encode()) as api:
            self.assertEqual(p.release_changelog("fixture", "v1.2.3", "a"*40), self.CHANGELOG)
            api.assert_called_once_with("fixture", f"repos/{p.SOURCE}/contents/release-notes/v1.2.3.md?ref=" + "a"*40)
        for bad in ("", "raw git log", "- @everyone", "- https://private.test", "- `code`", "- " + "😀"*630, "- a\n"*13, "- \x01"):
            with self.assertRaises(p.PipelineError): p.validate_changelog(bad)
        with patch.object(p, "api", return_value=b'{"type":"dir"}'):
            with self.assertRaises(p.PipelineError): p.release_changelog("fixture", "v1.2.3", "a"*40)
        self.assertLessEqual(len(p.discord_message("v123.456.789-debug", "`"*128, "- " + "x"*1248)["content"].encode("utf-16-le"))//2, 2000)

    def test_linear_history_fails_closed_for_merges_divergence_and_truncation(self):
        base, sha = "a"*40, "b"*40
        releases = [[{"draft":False,"published_at":"2026-01-02T00:00:00Z","body":f"Build revision: {base[:12]}."}]]
        for status, total, parents, accepted in (("ahead",1,[{"sha":base}],True),("ahead",1,[{"sha":base},{"sha":"c"*40}],False),("diverged",1,[{"sha":base}],False),("ahead",2,[{"sha":base}],False)):
            compare = [{"status":status,"total_commits":total,"commits":[{"sha":sha,"parents":parents}]}]
            replies = [json.dumps(x).encode() for x in (releases, {"sha":base}, compare)]
            with patch.object(p, "api", side_effect=replies):
                if accepted: p.check_linear_history("source", "public", sha)
                else:
                    with self.assertRaises(p.PipelineError): p.check_linear_history("source", "public", sha)

    def test_same_summary_in_release_and_discord_without_public_password(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); down = root / "verified-downloads"; down.mkdir()
            names = {p.sealed_name(platform)+suffix for platform in p.PLATFORMS for suffix in ("", ".sha256")}
            for name in names: (down / name).write_bytes(b"fixture")
            password = "fixture-password-only"
            captured = {}
            def quiet(args, **kw):
                if args[:3] == ["gh", "release", "create"]: captured["body"] = args[args.index("--notes")+1]
                if args[:3] == ["gh", "release", "view"]:
                    return json.dumps({"isDraft":True,"assets":[{"name":name} for name in names],"body":captured["body"]}).encode()
            with (patch.object(p, "ROOT", root), patch.object(p, "identity", return_value=("v1.2.3", "a"*40)), patch.dict(p.os.environ, {"RUNNER_TEMP":temp,"BUILD_PROFILE":"debug","GH_TOKEN":"fixture","SOURCE_READ_TOKEN":"fixture","GITHUB_SHA":"b"*40,"MOONDUSTRY_BUILD_PASSWORD":password}), patch.object(p, "release_changelog",return_value=self.CHANGELOG), patch.object(p,"checkout",return_value=root), patch.object(p, "check_sealed",side_effect=lambda path,*args,**kwargs:(path,path.with_name(path.name+".sha256"))),patch.object(p,"check_version"),patch.object(p,"api"),patch.object(p,"quiet",side_effect=quiet)):
                p.publish()
                self.assertTrue(captured["body"].endswith(self.CHANGELOG))
                self.assertNotIn(password,captured["body"])
                self.assertIn("Extract the platform folder directly from the .7z.", captured["body"])
                self.assertNotIn("extract the original platform archive", captured["body"])
                self.assertTrue(p.discord_message("v1.2.3-debug",password,p.notes_path().read_text(encoding="utf-8"))["content"].endswith(self.CHANGELOG))

    def test_072_recovery_provenance_is_exact_and_fail_closed(self):
        run = {"status":"completed", "conclusion":"cancelled", "head_sha":p.RECOVERY_072_PUBLIC_SHA,
               "head_branch":"main", "path":".github/workflows/official-release.yml"}
        rows = [{"name":name, "id":ident, "expired":False,
                 "workflow_run":{"id":p.RECOVERY_072_RUN, "head_sha":p.RECOVERY_072_PUBLIC_SHA}}
                for name, ident in p.RECOVERY_072_ARTIFACTS.items()]
        env = {"RELEASE_TAG":"v0.7.2", "SOURCE_SHA":p.RECOVERY_072_PRIVATE_SHA,
               "BUILD_PROFILE":"debug", "GITHUB_REPOSITORY":p.PUBLIC, "GITHUB_REF":"refs/heads/main", "GH_TOKEN":"fixture"}
        with patch.dict(p.os.environ, env):
            with patch.object(p, "api", side_effect=[json.dumps(run).encode(), json.dumps({"artifacts":rows}).encode()]):
                p.verify_recovery_072()
            for bad in ([dict(rows[0], expired=True), rows[1]], [dict(rows[0], id=999), rows[1]], rows[:1]):
                with patch.object(p, "api", side_effect=[json.dumps(run).encode(), json.dumps({"artifacts":bad}).encode()]):
                    with self.assertRaises(p.PipelineError): p.verify_recovery_072()
            with patch.dict(p.os.environ, {"RELEASE_TAG":"v0.7.3"}):
                with self.assertRaises(p.PipelineError): p.verify_recovery_072()
        payload = p.discord_message("v0.7.2-debug", "fixture-password-only", self.CHANGELOG, recovery_072=True)
        self.assertTrue(payload["content"].startswith("@everyone\n**Moondustry v0.7.2-debug**\n"))
        self.assertIn("macOS", payload["content"])

    def test_072_recovery_publishes_only_two_verified_platforms(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); down = root / "verified-downloads"; down.mkdir()
            names = {p.sealed_name(platform)+suffix for platform in ("windows-x64", "linux-x64") for suffix in ("", ".sha256")}
            for name in names: (down / name).write_bytes(b"fixture")
            captured = {}
            def quiet(args, **kw):
                if args[:3] == ["gh", "release", "create"]: captured["body"] = args[args.index("--notes")+1]
                if args[:3] == ["gh", "release", "view"]:
                    return json.dumps({"isDraft":True,"assets":[{"name":name} for name in names],"body":captured["body"]}).encode()
            with (patch.object(p,"ROOT",root), patch.object(p,"identity",return_value=("v0.7.2",p.RECOVERY_072_PRIVATE_SHA)), patch.dict(p.os.environ,{"RUNNER_TEMP":temp,"BUILD_PROFILE":"debug","GH_TOKEN":"fixture","SOURCE_READ_TOKEN":"fixture","GITHUB_SHA":"b"*40,"MOONDUSTRY_BUILD_PASSWORD":"fixture-password-only"}), patch.object(p,"release_changelog",return_value=self.CHANGELOG), patch.object(p,"checkout",return_value=root), patch.object(p,"check_sealed",side_effect=lambda path,*args,**kwargs:(path,path.with_name(path.name+".sha256"))) as seal, patch.object(p,"verify_recovery_072"), patch.object(p,"check_linear_history"), patch.object(p,"check_version"), patch.object(p,"api"), patch.object(p,"quiet",side_effect=quiet)):
                with self.assertRaisesRegex(p.PipelineError,"Incomplete or unexpected build artifact set"): p.publish()
                p.publish(recovery_072=True)
                self.assertEqual([call.args[1] for call in seal.call_args_list], ["windows-x64","linux-x64"])
                self.assertIn("macOS unavailable for this release", captured["body"])
                self.assertNotIn("fixture-password-only", captured["body"])

    def test_workflow_notifies_only_after_successful_publish(self):
        workflow = (p.ROOT / ".github/workflows/official-release.yml").read_text(encoding="utf-8")
        before, publish = workflow.split("  publish:\n", 1)
        self.assertEqual(before.count("DISCORD_WEBHOOK_URL:"), 1)
        self.assertLess(publish.index("run: python ci/pipeline.py publish"), publish.index("run: python ci/pipeline.py notify-discord"))
        self.assertNotIn("always()", publish)
        self.assertNotIn("continue-on-error", publish)
        self.assertEqual(publish.count("DISCORD_WEBHOOK_URL:"), 1)
        self.assertNotIn("DISCORD_WEBHOOK_URL", before.split("  build:\n", 1)[1])

    def test_both_version_aliases_block_publication(self):
        for existing in [b"v0.6.13\n", b"0.6.13\n"]:
            with patch.object(p, "api", return_value=existing):
                with self.assertRaises(ValueError): p.check_version("test", p.PUBLIC, "v0.6.13")
        for alias in ("v0.6.13", "0.6.13", "v0.6.13-release", "0.6.13-release"):
            with patch.object(p, "api", side_effect=[b"", b"[]", b"[]", b"[]", b"[]"]) as api:
                p.check_version("test", p.PUBLIC, "v0.6.13")
                self.assertTrue(any(f"tags/{alias}" in call.args[1] for call in api.call_args_list))


if __name__ == "__main__": unittest.main()
