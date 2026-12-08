import hashlib
import base64
import gzip
import json
from pathlib import Path
import tempfile
import unittest

from build_release import build_release


class BuildReleaseTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.source = self.root / "skills"
        self.output = self.root / "dist"
        self.manifests = self.root / "plugins"

    def write_skill(self, group="creative", name="screenwriting", version="1.2.0", content="Write a scene.",
                    *, localizations=None):
        skill = self.source / group / name
        (skill / "references").mkdir(parents=True, exist_ok=True)
        localized = "" if localizations is None else f"  localizations: {json.dumps(localizations, ensure_ascii=False)}\n"
        (skill / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: A production skill\n"
            f"metadata:\n  version: '{version}'\n{localized}---\n{content}\n"
            "[Guide](references/guide.md)\n", encoding="utf-8",
        )
        (skill / "references" / "guide.md").write_text("Guide", encoding="utf-8")
        return skill

    def build(self, output=None, tag="skills-v0.1.0", previous_index=None):
        return build_release(self.source, output or self.output, "OWNER/dreamhorse-skills", tag, previous_index,
                             manifests=self.manifests)

    def test_packages_skills_and_emits_versioned_downloads(self):
        self.write_skill()
        self.build()
        manifest = json.loads((self.output / "skills-index.json").read_text())
        self.assertEqual(manifest["schemaVersion"], 2)
        entry, = manifest["plugins"]
        self.assertEqual((entry["id"], entry["kind"], entry["version"]), ("screenwriting", "skills-only", "1.2.0"))
        self.assertEqual(entry["skills"], [{"id": "screenwriting", "group": "creative", "version": "1.2.0"}])
        self.assertEqual(entry["description"], "A production skill")
        self.assertNotIn("localizations", entry)
        self.assertTrue(entry["downloadUrl"].endswith("/download/skills-v0.1.0/screenwriting-1.2.0.json.gz"))
        archive = self.output / entry["archive"]
        self.assertEqual(entry["sha256"], hashlib.sha256(archive.read_bytes()).hexdigest())
        self.assertEqual(entry["size"], archive.stat().st_size)
        files = json.loads(gzip.decompress(archive.read_bytes()))["files"]
        self.assertEqual(set(files), {
            "plugin.json", "skills/screenwriting/SKILL.md", "skills/screenwriting/references/guide.md",
        })
        self.assertEqual(base64.b64decode(files["skills/screenwriting/references/guide.md"]), b"Guide")

    def test_packages_skill_localizations_with_english_as_default(self):
        localizations = {
            "en": {"name": "Screenwriting", "description": "Draft scenes and dialogue."},
            "zh-CN": {"name": "剧本创作"},
        }
        self.write_skill(localizations=localizations)
        entry, = self.build()["plugins"]
        self.assertEqual(entry["description"], localizations["en"]["description"])
        self.assertEqual(entry["localizations"], localizations)
        files = json.loads(gzip.decompress((self.output / entry["archive"]).read_bytes()))["files"]
        document = json.loads(base64.b64decode(files["plugin.json"]))
        self.assertEqual(document["localizations"], localizations)

    def test_rejects_localizations_without_a_complete_english_fallback(self):
        self.write_skill(localizations={"en": {"name": "Screenwriting"}, "zh-CN": {"description": "剧本创作"}})
        with self.assertRaisesRegex(ValueError, "require an English name and description"):
            self.build()

    def test_unchanged_package_is_reproducible_and_changed_package_requires_version_bump(self):
        self.write_skill()
        self.build()
        previous = self.output / "skills-index.json"
        next_output = self.root / "next"
        self.build(next_output, "skills-v0.2.0", previous)
        self.assertEqual(
            (self.output / "screenwriting-1.2.0.json.gz").read_bytes(),
            (next_output / "screenwriting-1.2.0.json.gz").read_bytes(),
        )
        self.write_skill(content="Updated guide.")
        with self.assertRaisesRegex(ValueError, "bump"):
            self.build(self.root / "invalid", "skills-v0.2.0", previous)
        self.write_skill(version="1.3.0", content="Updated guide.")
        self.build(self.root / "updated", "skills-v0.2.0", previous)

    def test_rejects_missing_reference_or_duplicate_id(self):
        skill = self.write_skill()
        (skill / "references" / "guide.md").unlink()
        with self.assertRaisesRegex(ValueError, "missing reference"):
            self.build()
        self.write_skill()
        self.write_skill(group="system")
        with self.assertRaisesRegex(ValueError, "duplicate skill id"):
            self.build()

    def test_forma_has_a_pinned_runtime_and_system_guides_stay_out_of_the_catalog(self):
        self.write_skill()
        self.write_skill(group="system", name="forma", localizations={
            "en": {"name": "Forma Modeling", "description": "Write a 3D model."},
        })
        self.write_skill(group="system", name="system-operation")
        manifest_dir = Path(__file__).resolve().parents[1] / "plugins"
        catalog = build_release(self.source, self.output, "OWNER/dreamhorse-skills", "skills-v0.1.0",
                                manifests=manifest_dir)
        self.assertEqual([entry["id"] for entry in catalog["plugins"]], ["forma", "screenwriting"])
        forma = catalog["plugins"][0]
        self.assertEqual(forma["kind"], "skills+runtime")
        self.assertEqual(forma["runtime"]["version"], "0.4.5")
        self.assertEqual(forma["localizations"]["en"]["name"], "Forma")
        self.assertEqual(forma["localizations"]["zh-CN"]["name"], "Forma 建模")
        self.assertEqual(forma["description"], forma["localizations"]["en"]["description"])
        self.assertEqual(forma["skills"][0]["id"], "forma")
        files = json.loads(gzip.decompress((self.output / forma["archive"]).read_bytes()))["files"]
        self.assertIn("skills/forma/SKILL.md", files)
        self.assertTrue(all(path.endswith(".md") for path in files if path.startswith("skills/")))
        self.assertIn("plugin.json", files)
        self.assertEqual(json.loads(base64.b64decode(files["plugin.json"]))["localizations"], forma["localizations"])

    def test_runtime_changes_require_a_plugin_version_bump(self):
        self.write_skill(group="system", name="forma")
        self.manifests.mkdir()
        path = self.manifests / "forma.json"
        manifest = json.loads((Path(__file__).resolve().parents[1] / "plugins" / "forma.json").read_text())
        path.write_text(json.dumps(manifest))
        self.build()
        manifest["runtime"]["version"] = "0.4.6"
        path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "bump"):
            self.build(self.root / "next", "skills-v0.2.0", self.output / "skills-index.json")

    def test_upgrade_from_zip_index_preserves_unchanged_skill_versions(self):
        self.write_skill()
        previous = self.root / "legacy-index.json"
        previous.write_text(json.dumps({
            "schemaVersion": 1,
            "skills": [{"id": "screenwriting", "version": "1.2.0", "sha256": "0" * 64}],
        }))
        catalog = self.build(previous_index=previous)
        self.assertEqual(catalog["plugins"][0]["version"], "1.2.0")
