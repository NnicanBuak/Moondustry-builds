"""Public CI orchestrator; never print private checkout or compiler diagnostics."""
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "NnicanBuak/Moondustry"
PUBLIC = "NnicanBuak/Moondustry-builds"
PLATFORMS = {
    "windows-x64": ("EOSSDK-Win64-Shipping.dll", "8388bf14d862eac527263d76a5fb144062622b3c38b6043286ccb7767ed6aaf9", ".zip"),
    "linux-x64": ("libEOSSDK-Linux-Shipping.so", "7e499189a490e7ed39f13cd752a95642ea7ef56da037d326e12eb26d39ac20ae", ".tar.gz"),
    "macos-arm64": ("libEOSSDK-Mac-Shipping.dylib", "9947d64bfb28ee49c946d3be676b86b45c24cdb47d0ad1617eae37963555eadf", ".tar.gz"),
}
EOS = ("VI_EOS_PRODUCT_ID", "VI_EOS_SANDBOX_ID", "VI_EOS_DEPLOYMENT_ID", "VI_EOS_CLIENT_ID", "VI_EOS_CLIENT_SECRET")


class PipelineError(ValueError):
    """Only fixed safe public validation messages."""


def require(condition, message):
    if not condition:
        raise PipelineError(message)


def profile():
    value = os.environ.get("BUILD_PROFILE", "release")
    require(value in ("debug", "release"), "Invalid build profile")
    return value


def publication_tag(base_tag, selected_profile):
    return base_tag + "-debug" if selected_profile == "debug" else base_tag


def identity():
    tag, sha = os.environ.get("RELEASE_TAG", ""), os.environ.get("SOURCE_SHA", "")
    require(re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag), "Invalid version tag")
    require(re.fullmatch(r"[0-9a-f]{40}", sha), "Invalid source SHA")
    require(os.environ.get("GITHUB_REPOSITORY") == PUBLIC and os.environ.get("GITHUB_REF") == "refs/heads/main", "Wrong workflow repository or ref")
    profile()
    return tag, sha


def quiet(args, *, cwd=None, env=None, capture=False, label="Command"):
    result = subprocess.run(args, cwd=cwd, env=env, stdout=subprocess.PIPE if capture else subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    require(result.returncode == 0, f"{label} failed (exit {result.returncode})")
    return result.stdout if capture else None


def api(token, endpoint, *extra):
    require(bool(token), "Required repository credential missing")
    env = {k: v for k, v in os.environ.items() if k not in {"MOONDUSTRY_BUILD_PASSWORD", "DISCORD_WEBHOOK_URL"}}
    env["GH_TOKEN"] = token
    return quiet(["gh", "api", endpoint, *extra], env=env, capture=True, label="GitHub verification")


def check_version(token, repo, tag):
    aliases = {tag, tag[1:]}
    if re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        aliases |= {tag + "-release", tag[1:] + "-release"}
    releases = api(token, f"repos/{repo}/releases?per_page=100", "--paginate", "--jq", ".[].tag_name").decode().splitlines()
    require(not aliases.intersection(releases), "Release version already exists")
    for alias in aliases:
        refs = json.loads(api(token, f"repos/{repo}/git/matching-refs/tags/{alias}"))
        require(isinstance(refs, list), "Unexpected tag response")
        require(not any(ref["ref"] == f"refs/tags/{alias}" for ref in refs), "Release tag already exists")


def validate_changelog(text):
    """Only explicitly authored player notes, not Git log or source excerpts."""
    notes = text.strip()
    require(bool(notes) and len(notes.encode("utf-16-le")) // 2 <= 1250, "Missing or oversized player changelog")
    lines = notes.splitlines()
    require(1 <= len(lines) <= 12 and all(line.startswith("- ") and line[2:].strip() and all(c.isprintable() for c in line) and not re.search(r"[<>@`\[\]\*]|https?://|www\.", line, re.I) for line in lines), "Changelog must be plain player-facing bullets")
    return notes


def release_changelog(token, tag, sha):
    document = json.loads(api(token, f"repos/{SOURCE}/contents/release-notes/{tag}.md?ref={sha}"))
    require(document.get("type") == "file" and document.get("encoding") == "base64", "Missing agent-authored version changelog")
    require(isinstance(document.get("size"), int) and 0 < document["size"] <= 8192, "Invalid changelog size")
    return validate_changelog(base64.b64decode(document["content"]).decode("utf-8"))


def check_linear_history(source_token, public_token, sha):
    # The public tag points at the orchestration repo, not the private source.
    pages = json.loads(api(public_token, f"repos/{PUBLIC}/releases?per_page=100", "--paginate", "--slurp"))
    releases = [r for page in pages for r in page if not r["draft"] and r["published_at"]]
    if not releases:
        return
    previous = max(releases, key=lambda r: r["published_at"])
    match = re.search(r"Build revision: ([0-9a-f]{12,40})\.", previous.get("body") or "")
    require(match is not None, "Previous release source revision missing")
    prefix = match.group(1)
    base = json.loads(api(source_token, f"repos/{SOURCE}/commits/{prefix}"))["sha"]
    require(re.fullmatch(r"[0-9a-f]{40}", base) and base.startswith(prefix), "Previous source revision mismatch")
    comparison = json.loads(api(source_token, f"repos/{SOURCE}/compare/{base}...{sha}?per_page=100", "--paginate", "--slurp"))
    require(bool(comparison) and all(page["status"] in ("ahead", "identical") for page in comparison), "Release source history is not a continuation of the previous release")
    commits = [commit for page in comparison for commit in page["commits"]]
    require(len({commit["sha"] for commit in commits}) == len(commits) == comparison[0]["total_commits"], "Cannot verify complete release commit range")
    require(all(len(commit["parents"]) <= 1 for commit in commits), "New merge commits detected; use rebase/fast-forward only")


def notes_path():
    return Path(os.environ["RUNNER_TEMP"]) / "player-release-notes.txt"


def checkout():
    _, sha = identity()
    token = os.environ.get("SOURCE_READ_TOKEN", "")
    require(bool(token), "Source credential missing")
    # No credential persisted in git config or printed to the run log.
    source = Path(os.environ["RUNNER_TEMP"]) / "private-source"
    require(not source.exists(), "Unexpected checkout directory")
    source.mkdir()
    auth = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.https://github.com/.extraheader", GIT_CONFIG_VALUE_0=f"Authorization: Basic {auth}")
    quiet(["git", "init", "-q"], cwd=source, label="Initialize temporary source")
    quiet(["git", "remote", "add", "origin", f"https://github.com/{SOURCE}.git"], cwd=source, label="Set source remote")
    quiet(["git", "fetch", "--depth=1", "--no-tags", "origin", sha], cwd=source, env=env, label="Fetch exact source")
    quiet(["git", "checkout", "--quiet", "--detach", "FETCH_HEAD"], cwd=source, label="Checkout exact source")
    require(quiet(["git", "rev-parse", "HEAD"], cwd=source, capture=True, label="Check revision").decode().strip() == sha, "Source revision mismatch")
    tag, _ = identity()
    version = tomllib.loads((source / "Cargo.toml").read_text(encoding="utf-8"))["workspace"]["package"]["version"]
    require(tag == f"v{version}", "Cargo version does not match release tag")
    return source


def preflight():
    tag, sha = identity()
    source_token = os.environ.get("SOURCE_READ_TOKEN", "")
    public_token = os.environ.get("GH_TOKEN", "")
    require(all(os.environ.get(n, "").strip() for n in EOS), "Missing EOS client configuration")
    archive_password()
    discord_webhook_path()
    source_head = json.loads(api(source_token, f"repos/{SOURCE}/git/ref/heads/main"))["object"]["sha"]
    require(source_head == sha, "Requested SHA is not the current private main")
    actual_tag = publication_tag(tag, profile())
    check_version(source_token, SOURCE, actual_tag)
    check_version(public_token, PUBLIC, actual_tag)
    manifest = json.loads(api(source_token, f"repos/{SOURCE}/contents/Cargo.toml?ref={sha}"))
    require(manifest.get("encoding") == "base64", "Unexpected manifest response")
    version = tomllib.loads(base64.b64decode(manifest["content"]).decode("utf-8"))["workspace"]["package"]["version"]
    require(tag == f"v{version}", "Cargo version does not match release tag")
    changelog = release_changelog(source_token, tag, sha)
    discord_message(actual_tag, archive_password(), changelog)
    check_linear_history(source_token, public_token, sha)
    print("Version, source revision, linear history, changelog and credentials validated.")


def digest(stream):
    return hashlib.file_digest(stream, "sha256").hexdigest()


def public_archive(path, platform, selected_profile="release"):
    require(selected_profile in ("release", "debug"), "Invalid package profile")
    runtime, runtime_sha, suffix = PLATFORMS[platform]
    top = f"moondustry-{platform}/"
    expected = {top + "moondustry" + (".exe" if platform.startswith("windows") else ""), top + runtime, top + "ThirdPartySoftwareNotice.txt", top + "build-profile.txt", top + "LICENSE.txt", top + "assets/materials.ron"}
    require(path.name == f"moondustry-{platform}{suffix}", "Unexpected archive name")
    sidecar = path.with_name(path.name + ".sha256")
    require(sidecar.is_file() and sidecar.stat().st_size <= 256, "Invalid checksum sidecar")
    with path.open("rb") as f:
        actual = digest(f)
    require(sidecar.read_text(encoding="ascii").split() == [actual, path.name], "Invalid archive checksum")
    normalize = lambda data: data.decode("utf-8-sig").replace("\r\n", "\n").strip()
    if suffix == ".zip":
        with zipfile.ZipFile(path) as z:
            entries = z.infolist()
            require(len(entries) == len(expected) and {e.filename for e in entries} == expected, "Unexpected archive members")
            require(all(not e.is_dir() and not stat.S_ISLNK(e.external_attr >> 16) for e in entries), "Non-file archive member")
            with z.open(top + runtime) as f:
                require(digest(f) == runtime_sha, "EOS runtime checksum mismatch")
            require(z.read(top + "build-profile.txt") == (selected_profile + "\n").encode("ascii"), "Wrong package profile")
            license_bytes = z.read(top + "LICENSE.txt")
    else:
        with tarfile.open(path, "r:gz") as t:
            entries = t.getmembers()
            require(len(entries) == len(expected) and {e.name for e in entries} == expected and all(e.isfile() for e in entries), "Unexpected archive members")
            with t.extractfile(top + runtime) as f:
                require(digest(f) == runtime_sha, "EOS runtime checksum mismatch")
            require(t.extractfile(top + "build-profile.txt").read() == (selected_profile + "\n").encode("ascii"), "Wrong package profile")
            license_bytes = t.extractfile(top + "LICENSE.txt").read()
    require(normalize(license_bytes) == normalize((ROOT / "LICENSE.txt").read_bytes()), "Distribution license mismatch")
    return (path, sidecar)


def verify_archive_shaders(archive, platform, source):
    """Independently scan the exact executable members just before encryption.

    Call only after public_archive has checked all names/types and the checksum.
    No private shader text or scan output is exposed to public logs/artifacts.
    """
    scanner = source / "scripts" / "check_shader_artifacts.py"
    require(scanner.is_file(), "Missing required protected shader verifier")
    exe_name = "moondustry.exe" if platform.startswith("windows-") else "moondustry"
    member = f"moondustry-{platform}/{exe_name}"
    # Copy only the expected regular executable, never archive-extract arbitrary names.
    with tempfile.TemporaryDirectory(prefix="moondustry-shader-verify-") as temp:
        executable = Path(temp) / exe_name
        with executable.open("wb") as target:
            if PLATFORMS[platform][2] == ".zip":
                with zipfile.ZipFile(archive) as package, package.open(member) as original:
                    shutil.copyfileobj(original, target)
            else:
                with tarfile.open(archive, "r:gz") as package, package.extractfile(member) as original:
                    shutil.copyfileobj(original, target)
        # Do not pass archive passwords, repository credentials, EOS configuration
        # or GitHub Actions command-file paths to this private-source subprocess.
        env = {k: v for k, v in os.environ.items() if k not in {"MOONDUSTRY_BUILD_PASSWORD", "DISCORD_WEBHOOK_URL", "SOURCE_READ_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "GITHUB_ENV", "GITHUB_OUTPUT", "GITHUB_PATH", "GITHUB_STEP_SUMMARY", "GITHUB_STATE", "GITHUB_EVENT_PATH"} and not k.startswith(("ACTIONS_", "VI_EOS_"))}
        quiet([sys.executable, str(scanner), str(executable)], cwd=source, env=env,
              label="Protected shader artifact verification")


def archive_password():
    value = os.environ.get("MOONDUSTRY_BUILD_PASSWORD", "")
    # User-selected password, never a workflow input or a repository variable.
    # Owner approved a shorter password only for this one debug prerelease.
    # All other tags/profiles retain the normal 12-character minimum.
    minimum = 7 if os.environ.get("RELEASE_TAG") == "v0.6.15" and profile() == "debug" else 12
    require(minimum <= len(value) <= 128 and value == value.strip() and all(ch.isprintable() for ch in value),
            "Missing or invalid archive encryption secret")
    return value


def seven_zip():
    # Explicit native install or known runner PATH; no untrusted downloaded scripts.
    for name in ("7zz", "7z", "7za"):
        command = shutil.which(name)
        if command:
            return command
    for path in (Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "7-Zip/7z.exe",):
        if path.is_file():
            return str(path)
    raise PipelineError("7-Zip unavailable")


def seven_run(args, password, *, cwd=None, capture=False, allow_failure=False):
    # Never echo command lines, password or archive contents. No shell expansion.
    env = {k: v for k, v in os.environ.items() if k not in {"MOONDUSTRY_BUILD_PASSWORD", "GH_TOKEN", "GITHUB_TOKEN", "SOURCE_READ_TOKEN"} and not k.startswith("VI_EOS_")}
    result = subprocess.run([seven_zip(), *args, "-p" + password], cwd=cwd, env=env,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, check=False)
    if allow_failure:
        return result.returncode
    require(result.returncode == 0, "7-Zip encryption or verification failed")
    return result.stdout if capture else None


def sealed_name(platform):
    return f"moondustry-{platform}.7z"


def check_sealed(path, platform, selected_profile, password):
    require(path.name == sealed_name(platform), "Unexpected encrypted archive name")
    checksum = path.with_name(path.name + ".sha256")
    require(checksum.is_file() and checksum.stat().st_size <= 256, "Invalid encrypted checksum sidecar")
    with path.open("rb") as f:
        require(checksum.read_text(encoding="ascii").split() == [digest(f), path.name], "Invalid encrypted archive checksum")
    # A deliberately incorrect password MUST fail even to list names (header encryption).
    wrong_password = "wrong-password-for-verification" if password != "wrong-password-for-verification" else "different-verification-password"
    require(seven_run(["l", "-slt", str(path)], wrong_password, allow_failure=True) != 0,
            "Encrypted archive header is readable without the secret")
    listing = seven_run(["l", "-slt", str(path)], password, capture=True).decode("utf-8", errors="replace")
    parts = listing.replace("\r\n", "\n").split("----------\n", 1)
    require(len(parts) == 2, "Unexpected 7-Zip listing")
    members = []
    for block in parts[1].strip().split("\n\n"):
        fields = dict(line.split(" = ", 1) for line in block.splitlines() if " = " in line)
        if not fields:
            continue
        require(fields.get("Encrypted") == "+" and "7zAES" in fields.get("Method", ""), "Non-AES encrypted member")
        require(fields.get("Folder", "-") == "-" and not fields.get("Symbolic Link"), "Non-file encrypted member")
        members.append(fields.get("Path"))
    inner = f"moondustry-{platform}{PLATFORMS[platform][2]}"
    require(len(members) == 2 and set(members) == {inner, inner + ".sha256"}, "Unexpected encrypted archive members")
    with tempfile.TemporaryDirectory(prefix="moondustry-verify-") as temp:
        private = Path(temp)
        # Never extract arbitrary names: the exact two regular names are checked above.
        seven_run(["x", "-y", "-o" + str(private), str(path)], password)
        require({p.name for p in private.iterdir()} == set(members), "Unexpected decrypted file set")
        public_archive(private / inner, platform, selected_profile)
    return path, checksum


def seal_archive(inner, platform, selected_profile, out, password):
    archive, sidecar = public_archive(inner, platform, selected_profile)
    path = out / sealed_name(platform)
    require(not path.exists(), "Encrypted archive already exists")
    # Original platform package stays intact; avoid another expensive compression pass.
    seven_run(["a", "-t7z", "-mhe=on", "-mx=0", str(path.resolve()), archive.name, sidecar.name],
              password, cwd=archive.parent)
    with path.open("rb") as f:
        value = digest(f)
    path.with_name(path.name + ".sha256").write_text(f"{value}  {path.name}\n", encoding="ascii")
    return check_sealed(path, platform, selected_profile, password)


def seal(platform):
    tag, _ = identity()
    require(platform in PLATFORMS, "Unknown platform")
    source = Path(os.environ["RUNNER_TEMP"]) / "private-source"
    selected_profile = profile()
    filename = f"moondustry-{platform}{PLATFORMS[platform][2]}"
    inner = source / "dist" / (tag + "-" + selected_profile) / filename
    # Independently validate the distributable archive and actual executable before
    # opening the encryption stage or staging any files for upload.
    public_archive(inner, platform, selected_profile)
    verify_archive_shaders(inner, platform, source)
    out = ROOT / "verified-artifact"
    require(not out.exists(), "Unexpected encrypted artifact staging directory")
    out.mkdir()
    seal_archive(inner, platform, selected_profile, out, archive_password())
    require({x.name for x in out.iterdir()} == {sealed_name(platform), sealed_name(platform) + ".sha256"}, "Unexpected public staging files")
    print(f"{platform} protected shader scan passed; AES-256 encrypted archive and SHA-256 only.")


def build(platform):
    tag, _ = identity()
    require(platform in PLATFORMS, "Unknown platform")
    source = Path(os.environ["RUNNER_TEMP"]) / "private-source"
    require(source.is_dir(), "Missing validated source checkout")
    # Compile without repository credentials, Actions command files or raw output.
    env = {k: v for k, v in os.environ.items() if k not in {"MOONDUSTRY_BUILD_PASSWORD", "DISCORD_WEBHOOK_URL", "SOURCE_READ_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "GITHUB_ENV", "GITHUB_OUTPUT", "GITHUB_PATH", "GITHUB_STEP_SUMMARY", "GITHUB_STATE", "GITHUB_EVENT_PATH"} and not k.startswith("ACTIONS_")}
    selected_profile = profile()
    env.update(CARGO_PROFILE_RELEASE_DEBUG="0", CARGO_PROFILE_RELEASE_STRIP="symbols",
               CARGO_PROFILE_DEV_DEBUG="0", CARGO_PROFILE_DEV_STRIP="debuginfo")
    require(all(env.get(n, "").strip() for n in EOS), "Missing EOS client configuration")
    print(f"Building {platform}; private compiler output suppressed.", flush=True)
    args = [sys.executable, "scripts/package.py", "--public", "--artifact-only-shaders", "--require-eos-credentials"]
    if selected_profile == "debug":
        args.append("--debug")
    # Do not publish compiler lines, source fragments, paths, or credential values.
    # Preserve only fixed diagnostic categories and recognized Rust error codes.
    result = subprocess.run(args, cwd=source, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, check=False)
    if result.returncode:
        output = result.stdout.decode("utf-8", errors="replace")
        labels = []
        categories = (
            ("cargo compilation", ("Cargo build failed for", "could not compile")),
            ("Rust type/name error", ("error[E",)),
            ("shader build/validation", ("shader validation", "shader compilation", "Shader artifact scan", "WGSL", "naga::")),
            ("linker", ("linking with", "linker command failed", "undefined reference", "unresolved external symbol")),
            ("dependency or toolchain", ("failed to download", "failed to get", "Rustup installation", "rust-version")),
            ("EOS SDK configuration", ("EOS SDK", "EOS-enabled build not found", "EOS runtime not found", "EOS runtime SHA-256 mismatch")),
            ("EOS executable linkage", ("Executable lacks EOS runtime linkage",)),
            ("missing executable", ("Executable not found:",)),
            ("archive validation", ("Unsafe public release archive", "EOS package incomplete", "Package profile mismatch")),
            ("filesystem or missing asset", ("FileNotFoundError", "No such file or directory", "PermissionError")),
            ("resource exhaustion", ("No space left on device", "out of memory", "SIGKILL", "signal: 9")),
        )
        for label, markers in categories:
            if any(marker.lower() in output.lower() for marker in markers):
                labels.append(label)
        # Allowlist rather than echoing arbitrary substrings from build output.
        rust_codes = ("E0061", "E0063", "E0277", "E0282", "E0308", "E0382",
                      "E0412", "E0425", "E0432", "E0433", "E0499", "E0502",
                      "E0596", "E0599", "E0609", "E0616")
        codes = [code for code in rust_codes if f"error[{code}]" in output]
        print("Safe build diagnostic: " + (", ".join(labels + codes) or "unclassified failure"), flush=True)
        require(False, f"{platform} {selected_profile} build and package failed (exit {result.returncode})")
    filename = f"moondustry-{platform}{PLATFORMS[platform][2]}"
    public_archive(source / "dist" / (tag + "-" + selected_profile) / filename, platform, selected_profile)
    print(f"{platform} verified locally; awaiting encryption before any upload.")


def publish():
    version, sha = identity()
    selected_profile = profile()
    tag = publication_tag(version, selected_profile)
    token = os.environ["GH_TOKEN"]
    root = ROOT / "verified-downloads"
    expected = {sealed_name(p) + s for p in PLATFORMS for s in ("", ".sha256")}
    require(root.is_dir() and {p.name for p in root.iterdir()} == expected and all(p.is_file() for p in root.iterdir()), "Incomplete or unexpected build artifact set")
    password = archive_password()
    assets = [f for p in PLATFORMS for f in check_sealed(root / sealed_name(p), p, selected_profile, password)]
    check_version(token, PUBLIC, tag)
    changelog = release_changelog(os.environ.get("SOURCE_READ_TOKEN", ""), version, sha)
    discord_message(tag, password, changelog)  # Check the final message before reserving a tag.
    notes_path().write_text(changelog, encoding="utf-8")
    public_sha = os.environ["GITHUB_SHA"]
    require(re.fullmatch(r"[0-9a-f]{40}", public_sha), "Invalid public release commit")
    api(token, f"repos/{PUBLIC}/git/refs", "--method", "POST", "-f", f"ref=refs/tags/{tag}", "-f", f"sha={public_sha}")
    notes = f"Official Moondustry {tag} builds for Windows x64, Linux x64 and macOS ARM64. Build revision: {sha[:12]}. Encrypted AES-256 InDev packages. Ask for the password in the authorized Discord tester channel. Open the .7z, then extract the original platform archive. Share official release links, not copies of the game."
    notes += "\n\n## Что нового\n" + changelog
    release_args = ["gh", "release", "create", tag, *map(str, assets), "--repo", PUBLIC, "--verify-tag", "--draft", "--title", f"Moondustry {tag}", "--notes", notes]
    if selected_profile == "debug":
        release_args.append("--prerelease")
    quiet(release_args, label="Create draft release")
    info = json.loads(quiet(["gh", "release", "view", tag, "--repo", PUBLIC, "--json", "assets,isDraft,body"], capture=True, label="Verify release assets and changelog"))
    require(info["isDraft"] and {a["name"] for a in info["assets"]} == expected and len(info["assets"]) == len(expected), "Incomplete draft release")
    require(info.get("body", "").strip() == notes.strip(), "Draft release changelog mismatch")
    quiet(["gh", "release", "edit", tag, "--repo", PUBLIC, "--draft=false"], label="Publish verified release")
    print(f"Published https://github.com/{PUBLIC}/releases/tag/{tag}")


def discord_webhook_path():
    # Accept only the configured Discord HTTPS API endpoint, never redirect or
    # forward the archive password to an arbitrary host. Keep URL out of logs.
    raw = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    match = re.fullmatch(r"https://discord\.com(/api/webhooks/[0-9]{17,20}/[A-Za-z0-9_-]+)", raw)
    require(match is not None, "Missing or invalid Discord webhook secret")
    return match.group(1)


def discord_message(tag, password, changelog):
    # A fenced code block preserves password punctuation and spaces. If the
    # password itself contains a fence, escape formatting punctuation instead.
    if "```" not in password:
        displayed = "```\n" + password + "\n```"
    else:
        displayed = re.sub(r"([\\`*_~|>#\[\]()<])", r"\\\1", password)
    content = f"**Moondustry {tag}**\nDownload: https://github.com/{PUBLIC}/releases/tag/{tag}\nArchive password (AES-256):\n{displayed}\n\n**Что нового**\n{validate_changelog(changelog)}"
    require(len(content.encode("utf-16-le")) // 2 <= 2000, "Discord message exceeds the allowed length")
    return {"content": content, "allowed_mentions": {"parse": []}}


def notify_discord():
    # Runs as its own step only after `publish` succeeds. Same workflow-run
    # secret as seal/publish; never placed in the public release or artifacts.
    version, _ = identity()
    tag = publication_tag(version, profile())
    target = discord_webhook_path() + "?wait=true"
    payload = json.dumps(discord_message(tag, archive_password(), notes_path().read_text(encoding="utf-8")), ensure_ascii=True).encode("utf-8")
    connection = http.client.HTTPSConnection("discord.com", timeout=20)
    try:
        connection.request("POST", target, body=payload,
                           headers={"Content-Type": "application/json", "User-Agent": "Moondustry-release-notifier"})
        response = connection.getresponse()
        require(response.status == 200, "Discord notification failed; release remains published")
        receipt = json.loads(response.read(65536))
        require(isinstance(receipt, dict) and re.fullmatch(r"[0-9]{17,20}", str(receipt.get("id", ""))),
                "Discord notification confirmation missing; release remains published")
    except (OSError, http.client.HTTPException, ValueError) as error:
        # Never output the request, response, URL, password, or exception text.
        if isinstance(error, PipelineError):
            raise
        raise PipelineError("Discord notification not confirmed; release remains published") from None
    finally:
        connection.close()
    print("Discord release notification confirmed.")


def request():
    if os.environ.get("GITHUB_EVENT_NAME") == "push":
        raw = json.loads((ROOT / "ci" / "build-request.json").read_text(encoding="utf-8"))
        tag, sha, selected = raw["version"], raw["source_sha"], raw["profile"]
    else:
        tag, sha, selected = os.environ["RELEASE_TAG"], os.environ["SOURCE_SHA"], os.environ.get("BUILD_PROFILE", "release")
    os.environ.update(RELEASE_TAG=tag, SOURCE_SHA=sha, BUILD_PROFILE=selected)
    identity()
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write(f"tag={tag}\nsha={sha}\nprofile={selected}\n")
    print(f"Validated request for {publication_tag(tag, selected)}.")


def main():
    try:
        command = sys.argv[1]
        if command == "request": request()
        elif command == "preflight": preflight()
        elif command == "checkout": checkout(); print("Exact private source checked out.")
        elif command == "build": build(sys.argv[2])
        elif command == "seal": seal(sys.argv[2])
        elif command == "publish": publish()
        elif command == "notify-discord": notify_discord()
        else: raise ValueError("Invalid CI stage")
    except PipelineError as error:
        print(str(error), file=sys.stderr)
        return 1
    except (ValueError, KeyError, OSError, tarfile.TarError, zipfile.BadZipFile, IndexError):
        # Do not echo arbitrary exception messages, paths, data, or tracebacks.
        print(f"CI stage failed: {sys.argv[1] if len(sys.argv)>1 and sys.argv[1] in ('request','preflight','checkout','build','seal','publish','notify-discord') else 'unknown'}. Private details suppressed.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
