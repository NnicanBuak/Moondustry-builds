import json
from pathlib import Path
import tempfile
import unittest
import metal_shader_probe as probe

class ProbeSafety(unittest.TestCase):
    def test_only_fixed_categories_and_numeric_positions(self):
        raw = "/private/secret/model.metal:144:3: error: unsupported secret source text\nsecret TOKEN=abc"
        report = probe.safe_diagnostics(raw)
        self.assertEqual(report, {"categories":["unsupported feature"], "positions":[{"line":144,"column":3}]})
        self.assertNotIn("secret", json.dumps(report))

    def test_native_test_location_retains_only_line_and_column(self):
        raw="thread panic at /private/crates/vi_render/src/model_tests.rs:123:45: secret source"
        report=probe.safe_diagnostics(raw)
        self.assertEqual(report["model_test_locations"],[{"line":123,"column":45}])
        self.assertNotIn("secret",json.dumps(report))

    def test_material_fixture_emits_only_known_id(self):
        raw="private shader/source info\nroughness has no visible effect\nsecret TOKEN=abc"
        report=probe.safe_diagnostics(raw)
        self.assertEqual(report["material_test_id"],2)
        self.assertNotIn("roughness",json.dumps(report))
        self.assertNotIn("secret",json.dumps(report))
        self.assertNotIn("material_test_id",probe.safe_diagnostics("arbitrary source has no visible effect"))

    def test_scene_metrics_release_only_complete_bounded_numeric_grid(self):
        rows = [f"authored_model_probe asset={a} pose={p} mode={m} visible=123 order=0 moving_order=1 history=2 exact=3"
                for a in range(3) for p in range(2) for m in range(6)]
        header = "test prefix ... authored_model_probe control=456\n"
        raw = header + "\n".join(rows) + "\nprivate shader source TOKEN=abc"
        metrics = probe.safe_scene_metrics(raw)
        self.assertEqual(len(metrics["rows"]), 36)
        self.assertEqual(metrics["control"], 456)
        self.assertNotIn("TOKEN", json.dumps(metrics))
        self.assertIsNone(probe.safe_scene_metrics(header + "\n".join(rows[:-1])))
        self.assertIsNone(probe.safe_scene_metrics(raw.replace("visible=123", "visible=99999", 1)))
        self.assertIsNone(probe.safe_scene_metrics(raw + "\n" + rows[0]))

    def test_reflection_metrics_release_only_complete_bounded_numeric_grid(self):
        rows = [f"authored_reflection_probe asset={a} pose={p} shadow={s} visible=123 changed=5 blue_off=0 blue_on=0 history=2"
                for a in range(3) for p in range(2) for s in range(2)]
        raw = "test prefix ... " + "\n".join(rows) + "\nprivate shader source TOKEN=abc"
        metrics = probe.safe_reflection_metrics(raw)
        self.assertEqual(len(metrics["rows"]), 12)
        self.assertNotIn("TOKEN", json.dumps(metrics))
        self.assertIsNone(probe.safe_reflection_metrics("\n".join(rows[:-1])))
        self.assertIsNone(probe.safe_reflection_metrics(raw.replace("changed=5", "changed=99999", 1)))
        self.assertIsNone(probe.safe_reflection_metrics(raw + "\n" + rows[0]))

    def test_manifest_uses_exact_named_artifacts_without_source(self):
        with tempfile.TemporaryDirectory() as d:
            target=Path(d); out=target/"debug"/"build"/"vi_render-test"/"out"; out.mkdir(parents=True)
            lines=[]
            for i,label in enumerate(probe.LABELS,1):
                k=f"{i:064x}"
                lines.append(f'(\"{k}\", \"{label}\", blah),')
                (out/f"shader_{k}.naga").write_bytes(b"not published")
                (out/f"shader_{k}_stage.spv").write_bytes(b"binary bytes")
            (out/"shader_artifacts.rs").write_text("\n".join(lines))
            result=probe.manifest(target)
            self.assertEqual(len(result),4)
            self.assertEqual(result[0]["module"],1)
            self.assertNotIn("not published",json.dumps(result))

if __name__ == "__main__": unittest.main()
