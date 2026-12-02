"""Read Make's descriptions of its Facebook Pages and Instagram Reel modules (read-only)."""

import json
import time

from engine.make import Make


def main():
    make = Make()
    for app, names in (("facebook-pages", ("uploadAReel",)), ("instagram-business", ("CreateAReelPost",))):
        data = make.call("GET", f"/imt/apps/{app}")["app"]
        print(f"{app} version {data.get('version')}")
        for action in data.get("actions", []):
            if action.get("name") in names:
                spec = json.dumps(action["parameters"])
                spec = spec.replace('"help":', '\n  "help":')
                print(f"MODULE {app}:{action['name']}  interface={json.dumps(action.get('interface'))[:300]}")
                print(f"PARAMS {spec[:6000]}")
        time.sleep(2)


if __name__ == "__main__":
    main()
