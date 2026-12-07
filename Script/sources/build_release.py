#!/usr/bin/env python3
"""Build a signed local app and optional DMG from LightCraft Importer sources."""
import argparse
import json
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import tempfile
import zipapp
from urllib.parse import urlsplit

SOURCE = Path(__file__).resolve().parent
PROJECT = SOURCE.parents[1]
NAME = "LightCraft Importer"
VERSION = re.search(r'^VERSION = "([^"]+)"', (SOURCE / "importer.py").read_text(), re.M)[1]
CHANNEL = "stable"
MINIMUM = "14.0"
ARCHITECTURES = ("arm64", "x86_64")
MODULES = ("runtime_cli.py", "importer.py", "importer_progress.py", "sd_import.py",
           "sd_preview.py", "dng.py")
PROGRAMS = {
    NAME: ("WatcherSettings", "ImporterInstallation", "ImporterIcon", "ImporterLocalization",
           "ImporterAppMenu", "ImporterPrerequisites", "ImporterLauncher"),
    "LightCraft SD Watcher": ("WatcherSettings", "SDCardWatcher"),
    "LightCraft Import Progress": ("ImporterProgress", "ImporterMetrics", "ImporterIcon",
                                  "ImporterLocalization", "ImporterAppMenu", "SDPhotoSelection"),
}


def command(*args):
    subprocess.run(args, check=True)


def make_runtime(directory, scratch):
    modules = scratch / "modules"
    modules.mkdir()
    for name in MODULES:
        shutil.copyfile(SOURCE / name, modules / name)
    zipapp.create_archive(modules, directory / f"{NAME}.pyz",
                          main="runtime_cli:entry", compressed=True)


def project_metadata():
    draft = SOURCE / "ProjectInfo.json"
    values = json.loads(draft.read_text(encoding="utf-8")) if draft.is_file() else {}
    allowed = {"licenseName", "projectURL", "licenseURL"}
    if not isinstance(values, dict) or set(values) - allowed:
        raise ValueError(f"Unknown fields in {draft}")
    for key, value in values.items():
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Invalid value for {key}")
        if key.endswith("URL"):
            url = urlsplit(value)
            if (url.scheme != "https" or not url.hostname or url.username or url.password
                    or (key == "projectURL" and url.hostname != "github.com")):
                raise ValueError(f"Expected a valid HTTPS URL for {key}")
    return {"version": VERSION, "build": VERSION, "channel": CHANNEL, **values}


def bundle_metadata(runtime, resources):
    catalog_path = SOURCE / "Localizations.json"
    catalogs = json.loads(catalog_path.read_text(encoding="utf-8"))
    shutil.copyfile(catalog_path, runtime / catalog_path.name)
    (runtime / "BuildInfo.json").write_text(json.dumps(project_metadata(), ensure_ascii=False, indent=2) + "\n",
                                           encoding="utf-8")
    for license_file in (PROJECT / "LICENSE", SOURCE / "LICENSE"):
        if license_file.is_file():
            shutil.copyfile(license_file, runtime / "LICENSE")
            break
    privacy = {
        "NSRemovableVolumesUsageDescription": "LightCraft Importer legge gli ORF e i JPEG selezionati sulla scheda SD.",
        "NSAppleEventsUsageDescription": "LightCraft Importer apre e chiude LightCraft in modo ordinato durante l’importazione.",
    }
    for language in ("it", "en", "fr", "de"):
        region = resources / (language + ".lproj")
        region.mkdir()
        (region / "InfoPlist.strings").write_bytes(plistlib.dumps(
            {key: text if language == "it" else catalogs[language][text] for key, text in privacy.items()},
            fmt=plistlib.FMT_BINARY,
        ))



def compile_program(name, sources, output, scratch):
    artifacts = []
    for architecture in ARCHITECTURES:
        target = scratch / f"{name}-{architecture}"
        command("/usr/bin/swiftc", "-O", "-target", f"{architecture}-apple-macos{MINIMUM}",
                "-module-cache-path", str(scratch / f"swift-cache-{architecture}"),
                *(str(SOURCE / f"{source}.swift") for source in sources), "-o", str(target))
        artifacts.append(str(target))
    command("/usr/bin/lipo", "-create", *artifacts, "-output", str(output))


def build_app(output, identity):
    app = output / f"{NAME}.app"
    with tempfile.TemporaryDirectory(prefix="lightcraft-build-") as work:
        scratch = Path(work).resolve()
        staging = scratch / app.name
        contents = staging / "Contents"
        executables = contents / "MacOS"
        resources = contents / "Resources"
        runtime = resources / "Runtime"
        runtime.mkdir(parents=True)
        executables.mkdir()
        make_runtime(runtime, scratch)
        bundle_metadata(runtime, resources)

        for name, sources in PROGRAMS.items():
            output_path = (executables if name == NAME else runtime) / name
            compile_program(name, sources, output_path, scratch)
            if name != NAME:
                sign(output_path, identity)

        shutil.copyfile(SOURCE / "LightCraft.icns", resources / "LightCraft.icns")
        spec = {
            "CFBundleDisplayName": NAME, "CFBundleName": NAME,
            "CFBundleExecutable": NAME, "CFBundleIdentifier": "eu.one-sys.lightcraft.importer",
            "CFBundlePackageType": "APPL", "CFBundleIconFile": "LightCraft",
            "CFBundleInfoDictionaryVersion": "6.0", "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION, "LSMinimumSystemVersion": MINIMUM, "NSHighResolutionCapable": True,
            "CFBundleDevelopmentRegion": "it", "CFBundleLocalizations": ["it", "en", "fr", "de"],
            "NSRemovableVolumesUsageDescription": "LightCraft Importer legge gli ORF e i JPEG selezionati sulla scheda SD.",
            "NSAppleEventsUsageDescription": "LightCraft Importer apre e chiude LightCraft in modo ordinato durante l’importazione.",
        }
        (contents / "Info.plist").write_bytes(plistlib.dumps(spec))
        sign(staging, identity)
        command("/usr/bin/codesign", "--verify", "--deep", "--strict", str(staging))
        command("/usr/bin/ditto", str(staging), str(app))
    return app


def sign(path, identity):
    flags = [] if identity == "-" else ["--timestamp", "--options", "runtime"]
    command("/usr/bin/codesign", "--force", "--sign", identity, *flags, str(path))


def build_dmg(app, destination, identity):
    with tempfile.TemporaryDirectory(prefix="lightcraft-dmg-") as work:
        source = Path(work).resolve()
        command("/usr/bin/ditto", str(app), str(source / app.name))
        (source / "Applications").symlink_to("/Applications", target_is_directory=True)
        bundled_license = app / "Contents" / "Resources" / "Runtime" / "LICENSE"
        if bundled_license.is_file():
            shutil.copyfile(bundled_license, source / "LICENSE")
        guide = (SOURCE / "QuickStart.txt").read_text(encoding="utf-8").replace("{version}", f"{VERSION} {CHANNEL}")
        metadata = project_metadata()
        for key in ("projectURL", "licenseURL"):
            if key in metadata:
                guide += "\n" + metadata[key] + "\n"
        (source / "Quick Start.txt").write_text(guide, encoding="utf-8")
        command("/usr/bin/hdiutil", "create", "-volname", NAME, "-srcfolder", str(source),
                "-format", "UDZO", str(destination))
        if identity != "-":
            command("/usr/bin/codesign", "--force", "--sign", identity, "--timestamp", str(destination))
        command("/usr/bin/hdiutil", "verify", str(destination))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=PROJECT / "Distribuzione")
    parser.add_argument("--identity", default="-", help="Developer ID Application identity, or - for ad hoc")
    parser.add_argument("--app-only", action="store_true")
    parser.add_argument("--dmg-only", action="store_true")
    args = parser.parse_args()
    if args.app_only and args.dmg_only:
        parser.error("--app-only and --dmg-only cannot be combined")
    output = args.out.resolve()
    output.mkdir(parents=True, exist_ok=True)
    app = output / f"{NAME}.app"
    dmg = output / f"{NAME} {VERSION}.dmg"
    if not args.dmg_only:
        if app.exists():
            parser.error(f"{app} exists; choose an empty output directory")
        build_app(output, args.identity)
    if not args.app_only:
        if dmg.exists() or not app.is_dir():
            parser.error("DMG output already exists or the compiled app is missing")
        build_dmg(app, dmg, args.identity)
    print(dmg if not args.app_only else app)


if __name__ == "__main__":
    main()
