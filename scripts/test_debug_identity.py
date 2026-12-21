"""Check the generated Xcode project without launching or signing the app."""
import json
from pathlib import Path
import subprocess

root = Path(__file__).resolve().parents[1] / 'ios'
expected = {'AutoCoach': 'com.padzy.autocoach'}


def check(project):
    data = subprocess.check_output(["plutil", "-convert", "json", "-o", "-", project])
    objects = json.loads(data)["objects"]
    found = {}
    for target in objects.values():
        if target.get("productType") != "com.apple.product-type.application":
            continue
        configs = objects[target["buildConfigurationList"]]["buildConfigurations"]
        found[target["name"]] = {objects[c]["name"]: objects[c]["buildSettings"]["PRODUCT_BUNDLE_IDENTIFIER"]
                                 for c in configs if objects[c]["name"] in ("Debug", "Release")}
    wanted = {name: {"Debug": app_id + ".dev", "Release": app_id} for name, app_id in expected.items()}
    if found != wanted:
        raise SystemExit(f"Bundle ID mismatch in {project}: {found} expected {wanted}")
    print(found)


# The iOS verify entry point builds the tracked project and generates only plists.
# Also check the source for the next full XcodeGen regeneration. No local config is needed.
check(root / "AutoCoach.xcodeproj/project.pbxproj")
spec = json.loads(subprocess.check_output([
    "/usr/bin/ruby", "-ryaml", "-rjson", "-e", "puts JSON.generate(YAML.load_file(ARGV.fetch(0)))",
    root / "project.yml",
]))
settings = spec["targets"]["AutoCoach"]["settings"]
if (settings["base"]["PRODUCT_BUNDLE_IDENTIFIER"] != expected["AutoCoach"]
        or settings["configs"]["Debug"]["PRODUCT_BUNDLE_IDENTIFIER"] != expected["AutoCoach"] + ".dev"):
    raise SystemExit("AutoCoach source and project IDs differ")
