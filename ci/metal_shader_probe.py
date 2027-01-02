"""Private source diagnostics on a public runner. Never print raw compiler output or upload source."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile

LABELS = ("glTF PBR", "glTF PBR fallback", "model shadow", "airborne grain compute")
DENY = {"SOURCE_READ_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "DISCORD_WEBHOOK_URL",
        "MOONDUSTRY_BUILD_PASSWORD", "GITHUB_ENV", "GITHUB_OUTPUT", "GITHUB_PATH",
        "GITHUB_STEP_SUMMARY", "GITHUB_STATE", "GITHUB_EVENT_PATH"}


def clean_env():
    return {k: v for k, v in os.environ.items() if k not in DENY
            and not k.startswith(("ACTIONS_", "VI_EOS_", "MOONDUSTRY_BUILD_PASSWORD"))}


def run(args, cwd, env, timeout):
    try:
        p = subprocess.run(args, cwd=cwd, env=env, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, check=False, timeout=timeout)
        return p.returncode, p.stdout.decode("utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return 124, ""
    except OSError:
        return 127, ""


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def safe_diagnostics(output):
    # Only numerical positions and fixed categories; never echo source text/paths.
    locs = re.findall(r"\.metal:(\d{1,7}):(\d{1,5}):\s*(?:fatal )?error:", output)
    lower = output.lower()
    categories = [tag for tag, clues in (
        ("toolchain", ("cannot execute", "unable to find", "metal toolchain", "not installed", "metaltoolchain", "xcrun: error")),
        ("invalid standard flag", ("invalid value", "invalid argument", "unknown argument", "unsupported option")),
        ("unsupported feature", ("unsupported", "not supported", "unavailable")),
        ("resource binding", ("binding", "buffer index", "texture index", "sampler index")),
        ("type or overload", ("no matching function", "cannot initialize", "invalid operands", "no viable conversion")),
        ("syntax", ("expected ", "undeclared identifier", "parse error")),
        ("GPU adapter unavailable", ("no suitable adapter", "no adapter", "adapter not found", "request_adapter")),
        ("validation", ("validation error", "invalid shader", "shader validation", "pipeline error")),
        ("render assertion", ("assertion", "panicked at", "test result: failed")),
    ) if any(clue in lower for clue in clues)]
    rust_locs=re.findall(r"model_tests\.rs:(\d{1,7}):(\d{1,5})",output)
    result={"categories": categories, "positions": [{"line": int(a), "column": int(b)} for a,b in locs[:20]]}
    if rust_locs: result["model_test_locations"]=[{"line":int(a),"column":int(b)} for a,b in rust_locs[:10]]
    # Fixed redacted material-test identifier only; never emit the panic text.
    for i, label in enumerate(("metallic", "roughness", "normal"), 1):
        if re.search(r"(?m)^"+label+r" has no visible effect\s*$", output):
            result["material_test_id"]=i
            break
    return result


def safe_scene_metrics(output):
    # Release no pixels, paths, asset names, shader text, or arbitrary log strings.
    # The test emits a fixed 3 x 2 x 6 diagnostic grid and positive control.
    controls = re.findall(r"(?m)authored_model_probe control=(\d{1,5})\s*$", output)
    pattern = (r"(?m)^authored_model_probe asset=([0-2]) pose=([0-1]) mode=([0-5]) "
               r"visible=(\d{1,5}) order=(\d{1,5}) moving_order=(\d{1,5}) "
               r"history=(\d{1,5}) exact=(\d{1,5})\s*$")
    rows = [tuple(map(int, row)) for row in re.findall(pattern, output)]
    keys = {(a, p, m) for a, p, m, *_ in rows}
    expected = {(a, p, m) for a in range(3) for p in range(2) for m in range(6)}
    if (len(controls) != 1 or not 100 < int(controls[0]) <= 65536
            or len(rows) != len(expected) or keys != expected
            or any(not 100 < row[3] <= 65536 or any(v > 65536 for v in row[4:]) for row in rows)):
        return None
    return {"control": int(controls[0]), "rows": [list(row) for row in sorted(rows)]}


def safe_reflection_metrics(output):
    # The scene harness emits only bounded counts for three assets, two distances,
    # and two shadow states. Never emit raw stdout or images from the private run.
    pattern = (r"(?m)(?:^|\s)authored_reflection_probe asset=([0-2]) pose=([0-1]) shadow=([0-1]) "
               r"visible=(\d{1,5}) changed=(\d{1,5}) blue_off=(\d{1,5}) blue_on=(\d{1,5}) "
               r"history=(\d{1,5})\s*$")
    rows = [tuple(map(int, row)) for row in re.findall(pattern, output)]
    expected = {(a, p, s) for a in range(3) for p in range(2) for s in range(2)}
    if (len(rows) != len(expected) or {(a,p,s) for a,p,s,*_ in rows} != expected
            or any(not 100 < r[3] <= 65536 or any(v > r[3] for v in r[4:7]) or r[7] > 65536 for r in rows)):
        return None
    return {"rows": [list(row) for row in sorted(rows)]}


def manifest(target):
    indices = sorted(set((target / "debug" / "build").glob("vi_render-*/out/shader_artifacts.rs")) | set(target.glob("*/debug/build/vi_render-*/out/shader_artifacts.rs")),
                     key=lambda p:p.stat().st_mtime, reverse=True)
    if not indices:
        indices = sorted(target.rglob("shader_artifacts.rs"),key=lambda p:p.stat().st_mtime,reverse=True)
    if not indices:
        raise RuntimeError("no generated shader index")
    out = indices[0].parent
    records = re.findall(r'\("([0-9a-f]{64})", "([^"\n]+)",', indices[0].read_text(encoding="utf-8"))
    result = []
    for i, label in enumerate(LABELS, 1):
        keys = [key for key, name in records if name == label]
        if len(keys) != 1:
            raise RuntimeError("missing targeted shader module")
        key = keys[0]
        spv = sorted(out.glob(f"shader_{key}*.spv"))
        result.append({"module": i, "assembled_wgsl_sha256": key,
                       "naga_ir_sha256": digest(out / f"shader_{key}.naga"),
                       "spirv_sha256": [digest(p) for p in spv]})
    return result


def emit_report(report):
    print(json.dumps(report, sort_keys=True), flush=True)


def checkout():
    import pipeline
    _, sha = pipeline.identity()
    token = os.environ.get("SOURCE_READ_TOKEN", "")
    head = json.loads(pipeline.api(token, f"repos/{pipeline.SOURCE}/git/ref/heads/main"))["object"]["sha"]
    if head != sha:
        comparison=json.loads(pipeline.api(token,f"repos/{pipeline.SOURCE}/compare/{sha}...{head}"))
        if comparison.get("status") not in ("ahead","identical") or comparison.get("merge_base_commit",{}).get("sha")!=sha:
            raise RuntimeError("source SHA is not in private main history")
    pipeline.checkout()
    print("Exact private source checked out; source and compiler output suppressed.", flush=True)


def native_reflection_probe(command, source, env, timeout=420):
    code, output = run(command + ["authored_model_reflection_probe", "--", "--ignored", "--nocapture", "--test-threads=1"], source, env, timeout)
    metrics = safe_reflection_metrics(output)
    ok = code == 0 and metrics is not None
    emit_report({"phase": "native_scene_reflection_probe", "status": "passed" if ok else "failed",
                 "exit": code, "metrics": metrics, **safe_diagnostics(output)})
    return int(not ok)


def probe(args):
    base = Path(args.scratch or os.environ.get("RUNNER_TEMP", tempfile.gettempdir())) / "moondustry-metal-diagnostic"
    base.mkdir(parents=True, exist_ok=True)
    source = Path(args.source or Path(os.environ["RUNNER_TEMP"]) / "private-source").resolve()
    target = Path(args.target or base / "target").resolve()
    msl = base / "msl"
    msl.mkdir(exist_ok=True)
    if list(msl.glob("*.metal")):
        raise RuntimeError("refusing stale MSL capture")
    env = clean_env()
    env.update(CARGO_TARGET_DIR=str(target), VI_MSL_CAPTURE_DIR=str(msl),
               VI_SHADER_CACHE_DIR=str(base / "cache"), VI_GLTF_CAPTURE_DIR=str(base / "images"),
               VI_SHADER_SOURCE="naga")
    command = ["cargo", "test", "--locked", "-p", "vi_render", "--lib",
               "--features", "precompiled-shaders-only"]
    if args.offline:
        command.insert(2, "--offline")
    if args.kind == "reflection":
        # The exact production shaders already passed the separate full probe.
        # This invocation saves hosted minutes by exercising only the real GPU scene.
        code, output = run(["swift", "-e", 'import Metal; print(MTLCreateSystemDefaultDevice() == nil ? "NO_GPU" : "GPU_PRESENT")'], source, env, 60)
        available = platform.system() == "Darwin" and code == 0 and output.strip() == "GPU_PRESENT"
        emit_report({"phase": "native_metal_adapter", "status": "available" if available else "unavailable_or_unknown"})
        return native_reflection_probe(command, source, env, timeout=900) if available else 1
    code, output = run(command + ["embedded_model_shaders_emit_msl", "--", "--test-threads=1"], source, env, 1800)
    if code:
        emit_report({"phase": "naga_msl_emit", "status": "failed", "exit": code, **safe_diagnostics(output)})
        return 1
    files = sorted(msl.glob("*.metal"))
    if not files:
        emit_report({"phase":"naga_msl_emit","status":"no_stage_files","test_executed":"1 passed" in output})
        return 1
    emit_report({"phase":"naga_msl_emit","status":"passed","stage_count":len(files)})
    manifest_failed=False
    try:
        modules=manifest(target)
    except (RuntimeError,OSError,UnicodeError):
        modules=[];manifest_failed=True
        emit_report({"phase":"shader_manifest","status":"unavailable"})
    emit_report({"phase": "shader_identity", "architecture": platform.machine(), "modules": modules,
                 "msl_sha256": [digest(p) for p in files], "stage_count": len(files)})
    if platform.system() != "Darwin":
        return 0
    code, output = run(["xcrun", "-sdk", "macosx", "-f", "metal"], source, env, 30)
    if code:
        emit_report({"phase": "apple_compiler", "status": "unavailable", "exit": code, **safe_diagnostics(output)})
        return 1
    failed = int(manifest_failed)
    # Compile a synthetic public shader first. A failed driver invocation must
    # not be misclassified as a problem in private shader code.
    toy=base/"baseline.metal"
    toy.write_text("#include <metal_stdlib>\nusing namespace metal;\nkernel void baseline(device uint* out [[buffer(0)]], uint id [[thread_position_in_grid]]) { out[id] = id; }\n")
    toy_air=base/"baseline.air"
    choices=(("metal2.4",["-std=metal2.4"]),("macos-metal2.4",["-std=macos-metal2.4"]),("compiler-default",[]))
    chosen=None
    for label,flags in choices:
        code,output=run(["xcrun","-sdk","macosx","metal",*flags,"-c",str(toy),"-o",str(toy_air)],source,env,60)
        emit_report({"phase":"apple_synthetic_baseline","standard":label,"exit":code,"status":"passed" if code==0 and toy_air.is_file() else "failed",**safe_diagnostics(output)})
        if code==0 and toy_air.is_file():chosen=flags;break
    if chosen is None:
        emit_report({"phase":"apple_compiler","status":"infrastructure_unavailable"})
        failed+=1
    for i, file in enumerate(files, 1):
        if chosen is None:break
        air = base / f"stage-{i}.air"
        code, output = run(["xcrun", "-sdk", "macosx", "metal", *chosen, "-c", str(file), "-o", str(air)], source, env, 180)
        ok = code == 0 and air.is_file() and air.stat().st_size > 0
        failed += not ok
        emit_report({"phase": "apple_compiler", "stage": i, "msl_sha256": digest(file),
                     "status": "passed" if ok else "failed", "exit": code, **safe_diagnostics(output)})
    # Hosted macOS runners may not expose an actual Metal GPU. Offline compilation is not a render test.
    code, output = run(["swift", "-e", 'import Metal; print(MTLCreateSystemDefaultDevice() == nil ? "NO_GPU" : "GPU_PRESENT")'], source, env, 60)
    available = code == 0 and output.strip() == "GPU_PRESENT"
    emit_report({"phase": "native_metal_adapter", "status": "available" if available else "unavailable_or_unknown"})
    if available:
        for test in ("gltf_pbr_gpu_regression", "camera_fade_blends_and_restores_opaque_model"):
            code, output = run(command + [test, "--", "--ignored", "--test-threads=1"], source, env, 420)
            failed += code != 0
            emit_report({"phase": "native_model_fixture", "test": test, "status": "passed" if code == 0 else "failed",
                         "exit": code, **safe_diagnostics(output)})
        code, output = run(command + ["authored_model_depth_order_probe", "--", "--ignored", "--nocapture", "--test-threads=1"], source, env, 420)
        metrics = safe_scene_metrics(output)
        ok = code == 0 and metrics is not None
        failed += not ok
        emit_report({"phase": "native_scene_depth_probe", "status": "passed" if ok else "failed",
                     "exit": code, "metrics": metrics, **safe_diagnostics(output)})
        failed += native_reflection_probe(command, source, env)
    return int(bool(failed))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=("checkout", "probe"))
    parser.add_argument("--source")
    parser.add_argument("--target")
    parser.add_argument("--scratch")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--kind", choices=("full", "reflection"), default="full")
    args = parser.parse_args()
    try:
        if args.stage == "checkout":
            checkout()
            return 0
        return probe(args)
    except Exception as error:
        kind=type(error).__name__
        allowed={"OSError","FileNotFoundError","PermissionError","KeyError","RuntimeError","ValueError","TypeError","AttributeError","UnicodeDecodeError"}
        emit_report({"phase":"infrastructure","category":kind if kind in allowed else "other","status":"failed"})
        print("Diagnostic infrastructure failed; private details suppressed.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
