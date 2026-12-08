import argparse
import base64
import gzip
import hashlib
import io
import json
from pathlib import Path
import re

import yaml


SKILL_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
VERSION = re.compile(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}")
REFERENCE_PATH = r"references/[A-Za-z0-9][A-Za-z0-9._-]*\.md"
REFERENCE_LINK = re.compile(rf"\]\(({REFERENCE_PATH})\)")
FRONTMATTER = re.compile(r"^---\n([\s\S]*?)\n---(?:\n|$)")
ENTRY_POINTS = {"SKILL.md", "SKILL.en.md"}
PLUGIN_KINDS = {"skills-only", "skills+runtime"}
MAX_RUNTIME_BYTES = 64 * 1024 * 1024
LOCALIZATION_LIMITS = {"name": 120, "description": 1024}


def skill_directory_files(directory):
    files = {}
    for path in sorted(directory.rglob("*")):
        name = path.relative_to(directory).as_posix()
        if path.is_symlink():
            raise ValueError(f"{directory.name}: symlink {name}")
        if path.is_dir() and name == "references":
            continue
        if not path.is_file() or not (name in ENTRY_POINTS or re.fullmatch(REFERENCE_PATH, name)):
            raise ValueError(f"{directory.name}: unsupported entry {name}")
        files[name] = path.read_bytes()
    if "SKILL.md" not in files:
        raise ValueError(f"{directory.name}: missing SKILL.md")
    return files


def read_localizations(value, source):
    if value is None:
        return {}
    english = value.get("en") if isinstance(value, dict) else None
    if not isinstance(english, dict) or not LOCALIZATION_LIMITS.keys() <= english.keys():
        raise ValueError(f"{source}: localizations require an English name and description")
    localizations = {}
    for language, strings in value.items():
        if language not in ("en", "zh-CN") or not isinstance(strings, dict):
            raise ValueError(f"{source}: invalid locale {language!r}")
        localizations[language] = {}
        for field, text in strings.items():
            limit = LOCALIZATION_LIMITS.get(field)
            if limit is None or not isinstance(text, str) or not 0 < len(text.strip()) <= limit:
                raise ValueError(f"{source}: invalid localizations.{language}.{field}")
            localizations[language][field] = text.strip()
    return localizations


def skill_metadata(skill_id, files):
    documents = {}
    localizations = {}
    for name in sorted(ENTRY_POINTS & files.keys()):
        content = files[name].decode("utf-8").replace("\r\n", "\n")
        frontmatter = FRONTMATTER.match(content)
        if not frontmatter:
            raise ValueError(f"{skill_id}/{name}: invalid frontmatter")
        data = yaml.safe_load(frontmatter[1])
        if not isinstance(data, dict) or data.get("name") != skill_id:
            raise ValueError(f"{skill_id}/{name}: name must match the skill directory")
        description = data.get("description")
        metadata = data.get("metadata")
        version = metadata.get("version") if isinstance(metadata, dict) else None
        if not isinstance(description, str) or not 0 < len(description.strip()) <= 1024:
            raise ValueError(f"{skill_id}/{name}: invalid description")
        if not isinstance(version, str) or not VERSION.fullmatch(version):
            raise ValueError(f"{skill_id}/{name}: version must be X.Y.Z")
        missing = set(REFERENCE_LINK.findall(content[frontmatter.end():])) - files.keys()
        if missing:
            raise ValueError(f"{skill_id}/{name}: missing reference {', '.join(sorted(missing))}")
        if name == "SKILL.md":
            localizations = read_localizations(metadata.get("localizations"), f"{skill_id}/{name}")
        documents[name] = (description.strip(), version)
    description, version = documents["SKILL.md"]
    if any(localized_version != version for _, localized_version in documents.values()):
        raise ValueError(f"{skill_id}: localized entry points must use the same version")
    return description, version, localizations


def create_plugin_archive(files):
    payload = {
        "schemaVersion": 1,
        "files": {name: base64.b64encode(content).decode("ascii") for name, content in sorted(files.items())},
    }
    output = io.BytesIO()
    with gzip.GzipFile(fileobj=output, mode="wb", filename="", mtime=0) as archive:
        archive.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    return output.getvalue()


def read_plugin_manifests(directory):
    if not directory or not directory.exists():
        return []
    manifests = {}
    for path in sorted(directory.iterdir()):
        if path.is_symlink() or not path.is_file() or path.suffix != ".json":
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError(f"{path.name}: invalid plugin manifest: {error}") from error
        if not isinstance(data, dict):
            raise ValueError(f"{path.name}: plugin manifest must be an object")
        plugin_id = data.get("id")
        if not isinstance(plugin_id, str) or not SKILL_ID.fullmatch(plugin_id) or len(plugin_id) > 64:
            raise ValueError(f"{path.name}: invalid plugin id")
        if plugin_id in manifests:
            raise ValueError(f"duplicate plugin id: {plugin_id}")
        manifests[plugin_id] = data
    return list(manifests.values())


def validate_runtime(plugin_id, runtime):
    if not isinstance(runtime.get("id"), str) or not SKILL_ID.fullmatch(runtime["id"]):
        raise ValueError(f"{plugin_id}: invalid runtime id")
    if not isinstance(runtime.get("version"), str) or not VERSION.fullmatch(runtime["version"]):
        raise ValueError(f"{plugin_id}: runtime version must be X.Y.Z")
    if runtime.get("source") != "npm":
        raise ValueError(f"{plugin_id}: unsupported runtime source")
    url = runtime.get("url")
    if not isinstance(url, str) or not url.startswith("https://"):
        raise ValueError(f"{plugin_id}: runtime url must use https")
    digest = runtime.get("sha512")
    try:
        decoded = base64.b64decode(digest, validate=True) if isinstance(digest, str) else b""
    except ValueError as error:
        raise ValueError(f"{plugin_id}: runtime sha512 must be base64") from error
    if len(decoded) != 64:
        raise ValueError(f"{plugin_id}: runtime sha512 must be a SHA-512 digest")
    max_bytes = runtime.get("maxBytes")
    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or not 0 < max_bytes <= MAX_RUNTIME_BYTES:
        raise ValueError(f"{plugin_id}: runtime maxBytes is invalid")
    for field in ("entry", "wasm"):
        value = runtime.get(field)
        if not isinstance(value, str) or not value.startswith("package/") or ".." in value.split("/"):
            raise ValueError(f"{plugin_id}: runtime {field} is invalid")


def validate_plugin_manifest(manifest, skills):
    plugin_id = manifest["id"]
    version = manifest.get("version")
    kind = manifest.get("kind")
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise ValueError(f"{plugin_id}: plugin version must be X.Y.Z")
    if not isinstance(kind, str) or kind not in PLUGIN_KINDS:
        raise ValueError(f"{plugin_id}: unsupported plugin kind")
    declared = manifest.get("skills")
    if not isinstance(declared, list) or not declared:
        raise ValueError(f"{plugin_id}: plugin must declare at least one skill")
    selected = []
    for item in declared:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            raise ValueError(f"{plugin_id}: invalid skill reference")
        skill_id = item["id"]
        skill = skills.get(skill_id)
        if not skill:
            raise ValueError(f"{plugin_id}: unknown skill {skill_id}")
        group = item.get("group", skill["group"])
        if group != skill["group"]:
            raise ValueError(f"{plugin_id}: group mismatch for {skill_id}")
        selected.append(skill_id)
    if len(set(selected)) != len(selected):
        raise ValueError(f"{plugin_id}: duplicate skill reference")
    runtime = manifest.get("runtime")
    if kind == "skills+runtime":
        if not isinstance(runtime, dict):
            raise ValueError(f"{plugin_id}: runtime is required")
        validate_runtime(plugin_id, runtime)
    elif runtime is not None or manifest.get("tools"):
        raise ValueError(f"{plugin_id}: skills-only plugins cannot declare a runtime or tools")
    for field in ("permissions", "tools"):
        values = manifest.get(field, [])
        if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
            raise ValueError(f"{plugin_id}: {field} must contain strings")
    return selected


def build_release(source, output, repository, tag, previous_index=None, manifests=None):
    if not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("repository must be OWNER/REPO")
    if not tag.startswith("skills-v") or not VERSION.fullmatch(tag.removeprefix("skills-v")):
        raise ValueError("release tag must be skills-vX.Y.Z")
    previous = {}
    previous_schema = None
    if previous_index:
        earlier = json.loads(previous_index.read_text(encoding="utf-8"))
        previous_schema = earlier.get("schemaVersion")
        if previous_schema not in (1, 2):
            raise ValueError("unsupported previous index schema")
        previous = {item["id"]: item for item in earlier.get("plugins", earlier.get("skills", []))}

    skills = {}
    for group in ("creative", "system"):
        group_dir = source / group
        if not group_dir.exists():
            continue
        if group_dir.is_symlink():
            raise ValueError(f"{group}: symlink is not a skill group")
        for directory in sorted(group_dir.iterdir()):
            skill_id = directory.name
            if directory.is_symlink() or not directory.is_dir() or not SKILL_ID.fullmatch(skill_id) or len(skill_id) > 64:
                raise ValueError(f"{group}/{skill_id}: invalid skill directory")
            if skill_id in skills:
                raise ValueError(f"duplicate skill id: {skill_id}")
            files = skill_directory_files(directory)
            description, version, localizations = skill_metadata(skill_id, files)
            skills[skill_id] = {
                "id": skill_id, "group": group, "version": version, "description": description,
                "localizations": localizations, "files": files,
            }
    if not skills:
        raise ValueError("no skills found")

    plugin_manifests = {}
    referenced = set()
    for plugin_manifest in read_plugin_manifests(manifests):
        skill_ids = validate_plugin_manifest(plugin_manifest, skills)
        duplicate = referenced.intersection(skill_ids)
        if duplicate:
            raise ValueError(f"skill already declared by another plugin: {', '.join(sorted(duplicate))}")
        referenced.update(skill_ids)
        plugin_manifests[plugin_manifest["id"]] = (plugin_manifest, skill_ids)

    base = f"https://github.com/{repository}/releases/download/{tag}"
    artifacts = {}
    plugins = {}

    def package(package_id, package_version, package_kind, description, skill_ids, runtime=None, extra=None,
                *, localizations):
        if package_id in plugins:
            raise ValueError(f"duplicate plugin id: {package_id}")
        if localizations:
            description = localizations["en"]["description"]
        if not isinstance(description, str) or not description.strip() or len(description) > 1024:
            raise ValueError(f"{package_id}: invalid description")
        files = {}
        for skill_id in skill_ids:
            skill = skills[skill_id]
            for name, content in skill["files"].items():
                files[f"skills/{skill_id}/{name}"] = content
        plugin_document = {
            "id": package_id, "version": package_version, "kind": package_kind,
            "skills": [{"id": skill_id, "group": skills[skill_id]["group"], "version": skills[skill_id]["version"]}
                       for skill_id in skill_ids],
            **({"localizations": localizations} if localizations else {}),
            **({"runtime": runtime} if runtime else {}),
            **(extra or {}),
        }
        files["plugin.json"] = (json.dumps(plugin_document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        data = create_plugin_archive(files)
        digest = hashlib.sha256(data).hexdigest()
        archive_name = f"{package_id}-{package_version}.json.gz"
        old = previous.get(package_id)
        if old:
            current_version = tuple(map(int, package_version.split(".")))
            old_version = tuple(map(int, old["version"].split(".")))
            if current_version < old_version:
                raise ValueError(f"{package_id}: version moved backwards")
            if previous_schema == 2 and current_version == old_version and digest != old.get("sha256"):
                raise ValueError(f"{package_id}: bump version before publishing a changed plugin")
        artifacts[archive_name] = data
        plugins[package_id] = {
            "id": package_id, "kind": package_kind, "version": package_version, "description": description.strip(),
            **({"localizations": localizations} if localizations else {}),
            "skills": plugin_document["skills"],
            **({"runtime": runtime} if runtime else {}),
            **({"permissions": extra["permissions"]} if extra and "permissions" in extra else {}),
            **({"tools": extra["tools"]} if extra and "tools" in extra else {}),
            **({"engines": extra["engines"]} if extra and "engines" in extra else {}),
            "archive": archive_name, "downloadUrl": f"{base}/{archive_name}",
            "sha256": digest, "size": len(data),
        }

    for plugin_manifest, skill_ids in plugin_manifests.values():
        first_skill = skills[skill_ids[0]]
        description = plugin_manifest.get("description", first_skill["description"])
        localizations = read_localizations(plugin_manifest.get("localizations"), plugin_manifest["id"])
        if not localizations and "description" not in plugin_manifest:
            localizations = first_skill["localizations"]
        package(
            plugin_manifest["id"], plugin_manifest["version"], plugin_manifest["kind"], description,
            skill_ids, plugin_manifest.get("runtime"),
            {key: plugin_manifest[key] for key in ("permissions", "tools", "engines") if key in plugin_manifest},
            localizations=localizations,
        )

    for skill_id, skill in skills.items():
        if skill_id in referenced or skill["group"] == "system":
            continue
        package(skill_id, skill["version"], "skills-only", skill["description"], [skill_id],
                localizations=skill["localizations"])

    if not plugins:
        raise ValueError("no plugins found")
    manifest = {
        "schemaVersion": 2,
        "releaseTag": tag,
        "plugins": [plugins[key] for key in sorted(plugins)],
    }
    output.mkdir(parents=True, exist_ok=True)
    for name, content in artifacts.items():
        (output / name).write_bytes(content)
    (output / "skills-index.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


def main():
    cli = argparse.ArgumentParser(description="Build versioned DreamHorse skill and plugin packages.")
    cli.add_argument("--repo", required=True, help="GitHub OWNER/REPO")
    cli.add_argument("--tag", required=True, help="release tag skills-vX.Y.Z")
    cli.add_argument("--skills", type=Path, default=Path(__file__).parent / "skills")
    cli.add_argument("--manifests", type=Path, default=Path(__file__).parent / "plugins")
    cli.add_argument("--output", type=Path, default=Path("dist"))
    cli.add_argument("--previous-index", type=Path)
    args = cli.parse_args()
    try:
        manifest = build_release(args.skills, args.output, args.repo, args.tag, args.previous_index, args.manifests)
    except (OSError, ValueError, yaml.YAMLError) as error:
        cli.exit(1, f"Release build failed: {error}\n")
    print(f"Built {len(manifest['plugins'])} plugin packages in {args.output}")


if __name__ == "__main__":
    main()
