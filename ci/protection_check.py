"""Private source compatibility check. No code, compiler logs, or binaries are published."""
import json
import os
from pathlib import Path
import subprocess
import sys
import pipeline as p


def check_request():
    request = json.loads((p.ROOT / "ci/protection-request.json").read_text(encoding="utf-8"))
    os.environ.update(RELEASE_TAG=request["version"], SOURCE_SHA=request["source_sha"], BUILD_PROFILE="debug")
    return p.identity()


def private_command(args, source, env, label):
    result = subprocess.run(args, cwd=source, env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, check=False)
    p.require(result.returncode == 0, f"{label} failed (exit {result.returncode}); private details suppressed.")
    print(label + " passed.", flush=True)


def main():
    try:
        tag, sha = check_request()
        if sys.argv[1] == "checkout":
            token = os.environ.get("SOURCE_READ_TOKEN", "")
            relation = json.loads(p.api(token, f"repos/{p.SOURCE}/compare/{sha}...main"))
            p.require(relation.get("status") in ("identical", "ahead") and relation.get("merge_base_commit", {}).get("sha") == sha,
                      "Requested source must belong to private main")
            p.checkout()
            print("Exact private source checked out.")
            return 0
        p.require(sys.argv[1] == "verify" and sys.argv[2] in p.PLATFORMS, "Invalid validation request")
        platform = sys.argv[2]
        source = Path(os.environ["RUNNER_TEMP"]) / "private-source"
        p.require(source.is_dir(), "Private checkout missing")
        env = {k: v for k, v in os.environ.items()
               if k not in {"SOURCE_READ_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "MOONDUSTRY_BUILD_PASSWORD",
                            "GITHUB_ENV", "GITHUB_OUTPUT", "GITHUB_PATH", "GITHUB_STEP_SUMMARY",
                            "GITHUB_STATE", "GITHUB_EVENT_PATH"} and not k.startswith(("ACTIONS_", "VI_EOS_"))}
        env.update(VI_EOS_OFFLINE="1", CARGO_PROFILE_DEV_DEBUG="0", CARGO_PROFILE_DEV_STRIP="debuginfo",
                   CARGO_INCREMENTAL="0", CARGO_TARGET_DIR=str(source / "target" / "protection-check"))
        private_command(["cargo", "build", "--locked", "-p", "vi_game", "--bin", "moondustry",
                         "--features", "precompiled-shaders-only"], source, env, "Artifact-only native debug build")
        suffix = ".exe" if platform.startswith("windows") else ""
        executable = source / "target/protection-check/debug" / ("moondustry" + suffix)
        private_command([sys.executable, "scripts/check_shader_artifacts.py", str(executable)], source, env,
                        "Raw WGSL absence check")
        private_command(["cargo", "test", "--locked", "-p", "vi_render",
                         "--features", "precompiled-shaders-only", "--lib", "shader_src::tests"],
                        source, env, "Shader artifact identity and Metal emission tests")
        print("Compatibility check complete; no build assets uploaded. Native hardware performance not tested.")
        return 0
    except p.PipelineError as e:
        print(str(e), file=sys.stderr)
        return 1
    except (ValueError, KeyError, OSError, IndexError):
        print("Protection check failed; private details suppressed.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

